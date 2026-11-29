import json
from pathlib import Path

import httpx2
import pytest
from google.genai import errors

from classificador.classification.gemini import (
    PROMPT_VERSION,
    SYSTEM_PROMPT,
    BatchOut,
    GeminiClassifier,
    parse_labels,
)
from classificador.classification.model import DescriptionToClassify, RawLabel
from classificador.classification.ports import LlmUnavailableError
from classificador.common.retry import Backoff, RateLimiter
from classificador.domain.categories import AccountingCategory

FIXTURES = Path(__file__).parent / "fixtures"
BATCH = [
    DescriptionToClassify("pag ifood", "PAG*IFOOD SAO PAULO", "debito"),
    DescriptionToClassify("uber trip", "UBER *TRIP", "debito"),
    DescriptionToClassify("pix recebido maria", "PIX RECEBIDO MARIA", "credito"),
]


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text()


def rate_limit_error(retry_delay: str | None = "17s") -> errors.ClientError:
    details = [{"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": retry_delay}]
    return errors.ClientError(
        429,
        {
            "error": {
                "code": 429,
                "status": "RESOURCE_EXHAUSTED",
                "message": "quota",
                "details": details if retry_delay else [],
            }
        },
    )


class ScriptedTransport:
    """Devolve (ou levanta) as respostas na ordem; guarda os prompts recebidos."""

    def __init__(self, *responses: str | Exception | None) -> None:
        self.responses = list(responses)
        self.prompts: list[str] = []

    async def __call__(self, prompt: str) -> str | None:
        self.prompts.append(prompt)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def classifier(transport: ScriptedTransport, sleeps: list[float]) -> GeminiClassifier:
    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)

    return GeminiClassifier(
        model="gemini-test",
        transport=transport,
        rate_limiter=RateLimiter(per_minute=6_000, sleep=sleep),
        backoff=Backoff(max_attempts=3, base_delay_s=1, sleep=sleep, random=lambda: 0.5),
    )


async def test_resposta_valida() -> None:
    transport = ScriptedTransport(fixture("gemini_resposta_valida.json"))

    labels = await classifier(transport, []).classify(BATCH)

    assert labels == [
        RawLabel(0, "alimentacao", 0.97),
        RawLabel(1, "transporte", 0.93),
        RawLabel(2, "transferencias", 0.55),
    ]
    sent = json.loads(transport.prompts[0])
    assert sent[0] == {"id": 0, "descricao": "PAG*IFOOD SAO PAULO", "tipo": "debito"}
    assert sent[2]["tipo"] == "credito"


async def test_pydantic_recusa_itens_ruins_e_mantem_os_bons() -> None:
    transport = ScriptedTransport(fixture("gemini_resposta_com_itens_ruins.json"))

    labels = await classifier(transport, []).classify(BATCH)

    assert labels == [RawLabel(0, "alimentacao", 0.97)]


@pytest.mark.parametrize("text", [None, "", "não é json", "[]", '{"itens": []}', '{"items": "x"}'])
def test_resposta_inutilizavel_nao_levanta(text: str | None) -> None:
    assert parse_labels(text, expected=3) == []


async def test_429_espera_o_retry_delay_e_tenta_de_novo() -> None:
    sleeps: list[float] = []
    transport = ScriptedTransport(rate_limit_error("17s"), fixture("gemini_resposta_valida.json"))

    labels = await classifier(transport, sleeps).classify(BATCH)

    assert len(labels) == 3
    assert 17 in sleeps


async def test_erros_transitorios_esgotados_viram_llm_unavailable() -> None:
    transport = ScriptedTransport(
        errors.ServerError(503, {"error": {"code": 503, "status": "UNAVAILABLE"}}),
        httpx2.ConnectTimeout("timeout"),
        rate_limit_error(None),
    )

    with pytest.raises(LlmUnavailableError, match="429"):
        await classifier(transport, []).classify(BATCH)
    assert len(transport.prompts) == 3


async def test_erro_de_configuracao_nao_e_repetido() -> None:
    """Chave inválida ou modelo inexistente: repetir não resolve."""
    transport = ScriptedTransport(
        errors.ClientError(403, {"error": {"code": 403, "status": "PERMISSION_DENIED"}})
    )

    with pytest.raises(errors.ClientError):
        await classifier(transport, []).classify(BATCH)
    assert len(transport.prompts) == 1


def test_schema_restringe_a_categoria_ao_enum() -> None:
    schema = BatchOut.model_json_schema()
    enum = schema["$defs"]["AccountingCategory"]["enum"]

    assert enum == [category.value for category in AccountingCategory]


def test_prompt_lista_todas_as_categorias_e_a_versao_deriva_do_texto() -> None:
    for category in AccountingCategory:
        assert f"- {category.value} (" in SYSTEM_PROMPT
    assert PROMPT_VERSION.startswith("v1-")
    assert len(PROMPT_VERSION) == len("v1-") + 8
