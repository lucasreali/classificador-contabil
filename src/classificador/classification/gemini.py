"""Adapter do Gemini (SDK oficial google-genai) com saída estruturada.

O modelo recebe um JSON schema (response_schema) gerado de um model do Pydantic, com a
categoria restrita ao enum. Mesmo assim, a resposta passa de novo pelo Pydantic, item a
item: o schema orienta o modelo, mas quem garante o contrato é a validação deste lado.
"""

import hashlib
import json
import logging
import re
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

import httpx2
from google import genai
from google.genai import errors, types
from pydantic import BaseModel, Field, ValidationError

from classificador.classification.model import DescriptionToClassify, RawLabel
from classificador.classification.ports import LlmClassifier, LlmUnavailableError
from classificador.common.retry import Backoff, RateLimiter, RetryableError
from classificador.domain.categories import CRITERIA, LABELS, AccountingCategory

logger = logging.getLogger(__name__)

_RETRYABLE_STATUS = {408, 429, 500, 502, 503, 504}


class LabelOut(BaseModel):
    id: int = Field(description="o mesmo id recebido na entrada")
    category: AccountingCategory
    confidence: float = Field(ge=0, le=1, description="0 a 1: o quanto a categoria é certa")


class BatchOut(BaseModel):
    items: list[LabelOut]


def build_system_prompt() -> str:
    categories = "\n".join(
        f"- {category.value} ({LABELS[category]}): {CRITERIA[category]}"
        for category in AccountingCategory
    )
    return f"""Você classifica lançamentos de extratos bancários brasileiros em categorias
contábeis. Cada item tem um id, a descrição como aparece no extrato e o tipo (debito,
credito ou misto, pelo sinal dos valores).

Categorias permitidas (use só o código antes do parêntese):
{categories}

Regras:
- Devolva exatamente um item por id recebido, com o mesmo id.
- Descrições de extrato vêm abreviadas e com ruído: prefixos de adquirente (PAG*, MP*,
  PG*, EC*), cidade, números de parcela ou de cartão. Classifique pelo estabelecimento.
- Use o tipo: um crédito de PIX de pessoa física é transferencia; um crédito com
  SALARIO, PROVENTOS ou PRO LABORE é salario_receitas.
- confidence mede sua certeza: perto de 1 só quando o estabelecimento é inequívoco;
  abaixo de 0.6 quando a descrição é genérica ou ambígua.
- Se nada se aplica com segurança, use outros. Nunca invente categoria fora da lista."""


SYSTEM_PROMPT = build_system_prompt()
# A versão sai do próprio texto do prompt (e do schema): mudar o prompt muda a versão, e o
# cache classificado com o prompt antigo é refeito. Não depende de lembrar de incrementar.
PROMPT_VERSION = (
    "v1-"
    + hashlib.sha256(
        (SYSTEM_PROMPT + json.dumps(BatchOut.model_json_schema(), sort_keys=True)).encode()
    ).hexdigest()[:8]
)

# (prompt do usuário) -> texto da resposta. Substituível nos testes.
Transport = Callable[[str], Awaitable[str | None]]


class GeminiClassifier(LlmClassifier):
    def __init__(
        self,
        *,
        model: str,
        transport: Transport,
        rate_limiter: RateLimiter,
        backoff: Backoff,
    ) -> None:
        self._model = model
        self._transport = transport
        self._limiter = rate_limiter
        self._backoff = backoff

    @classmethod
    def create(
        cls,
        *,
        api_key: str,
        model: str,
        requests_per_minute: float,
        timeout_s: float,
        backoff: Backoff | None = None,
    ) -> "GeminiClassifier":
        client = genai.Client(
            api_key=api_key,
            # Uma tentativa por chamada no SDK: o retry é nosso, com jitter e retryDelay.
            http_options=types.HttpOptions(
                timeout=int(timeout_s * 1000), retry_options=types.HttpRetryOptions(attempts=1)
            ),
        )
        config = types.GenerateContentConfig(
            system_instruction=SYSTEM_PROMPT,
            response_mime_type="application/json",
            response_schema=BatchOut,
        )

        async def transport(prompt: str) -> str | None:
            response = await client.aio.models.generate_content(
                model=model, contents=prompt, config=config
            )
            return response.text

        return cls(
            model=model,
            transport=transport,
            rate_limiter=RateLimiter(requests_per_minute),
            backoff=backoff or Backoff(),
        )

    @property
    def model(self) -> str:
        return self._model

    @property
    def prompt_version(self) -> str:
        return PROMPT_VERSION

    async def classify(self, batch: Sequence[DescriptionToClassify]) -> list[RawLabel]:
        prompt = json.dumps(
            [
                {"id": index, "descricao": item.sample, "tipo": item.direction}
                for index, item in enumerate(batch)
            ],
            ensure_ascii=False,
        )

        async def call() -> str | None:
            await self._limiter.acquire()
            try:
                return await self._transport(prompt)
            except errors.APIError as error:
                if error.code in _RETRYABLE_STATUS:
                    raise RetryableError(
                        f"Gemini {error.code} {error.status}", _retry_delay_s(error)
                    ) from error
                raise
            except (httpx2.TimeoutException, httpx2.NetworkError) as error:
                raise RetryableError(f"Gemini inacessível: {type(error).__name__}") from error

        def log_retry(error: RetryableError, attempt: int, delay: float) -> None:
            logger.warning("%s; tentativa %d, nova em %.1fs", error, attempt, delay)

        try:
            text = await self._backoff.run(call, on_retry=log_retry)
        except RetryableError as error:
            raise LlmUnavailableError(str(error)) from error
        return parse_labels(text, expected=len(batch))


def parse_labels(text: str | None, *, expected: int) -> list[RawLabel]:
    """Valida item a item: um item ruim não descarta os bons do mesmo lote."""
    if not text:
        logger.warning("Gemini devolveu resposta vazia; o lote vai para revisão")
        return []
    try:
        data: Any = json.loads(text)
    except json.JSONDecodeError:
        logger.warning("Gemini devolveu JSON inválido; o lote vai para revisão")
        return []
    raw_items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(raw_items, list):
        logger.warning("Gemini devolveu JSON sem a lista items; o lote vai para revisão")
        return []

    labels: list[RawLabel] = []
    rejected = 0
    for raw in raw_items:
        try:
            item = LabelOut.model_validate(raw)
        except ValidationError:
            rejected += 1
            continue
        labels.append(RawLabel(item.id, item.category.value, item.confidence))
    if rejected or len(labels) != expected:
        logger.warning(
            "Gemini: %d de %d itens válidos (%d recusados pelo Pydantic)",
            len(labels),
            expected,
            rejected,
        )
    return labels


def _retry_delay_s(error: errors.APIError) -> float | None:
    """O 429 do Gemini traz google.rpc.RetryInfo com retryDelay (ex.: "17s")."""
    details = error.details.get("error", {}).get("details", []) if error.details else []
    for detail in details if isinstance(details, list) else []:
        delay = detail.get("retryDelay") if isinstance(detail, dict) else None
        if isinstance(delay, str) and (match := re.fullmatch(r"(\d+(?:\.\d+)?)s", delay)):
            return float(match.group(1))
    return None
