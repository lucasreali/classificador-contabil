"""Tratamento de uma mensagem de classificação, no mesmo padrão de entrega do RabbitMQ:

- ack manual: a mensagem só sai da fila depois de tratada ou encaminhada;
- falha transitória com tentativas restantes: republica na fila de retry do próximo nível;
- tentativas esgotadas ou falha inesperada: republica na DLQ e marca `failed`;
- republicar e esperar a confirmação do broker ANTES do ack: se o worker cair entre os
  dois, a mensagem duplica (inofensivo, a classificação é idempotente), mas nunca se perde.
"""

import logging
from abc import ABC, abstractmethod
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Protocol

import psycopg
from pydantic import ValidationError

from classificador.classification.ports import ClassificationRepository, LlmUnavailableError
from classificador.classification.service import ClassificationService
from classificador.domain.events import ClassificationRequest
from classificador.messaging.topology import Topology
from classificador.worker.metrics import WorkerMetrics

logger = logging.getLogger(__name__)

RETRY_COUNT_HEADER = "x-retry-count"
_MAX_HEADER_TEXT = 1_000

# Vale tentar de novo mais tarde: o provedor ou o banco estavam fora.
_TRANSIENT = (LlmUnavailableError, psycopg.OperationalError)


class Message(Protocol):
    """O pedaço de aio_pika.IncomingMessage que o handler usa."""

    @property
    def body(self) -> bytes: ...
    @property
    def headers(self) -> Mapping[str, object]: ...
    @property
    def type(self) -> str | None: ...
    async def ack(self) -> None: ...
    async def nack(self, *, requeue: bool = True) -> None: ...


class Republisher(ABC):
    @abstractmethod
    async def republish(self, queue: str, message: Message, headers: dict[str, object]) -> None:
        """Publica uma cópia da mensagem em `queue` e só retorna com a confirmação do broker."""


class ClassificationHandler:
    def __init__(
        self,
        service: ClassificationService,
        repository: ClassificationRepository,
        republisher: Republisher,
        topology: Topology,
        metrics: WorkerMetrics,
    ) -> None:
        self._service = service
        self._repo = repository
        self._republisher = republisher
        self._topology = topology
        self._metrics = metrics

    @property
    def max_retries(self) -> int:
        return len(self._topology.retries)

    async def handle(self, message: Message) -> None:
        try:
            await self._route(message)
        except Exception:
            # Nem o encaminhamento funcionou (ex.: broker instável): devolve para a fila.
            logger.exception("falha ao encaminhar mensagem; devolvida à fila")
            await message.nack(requeue=True)
            return
        await message.ack()

    async def _route(self, message: Message) -> None:
        try:
            request = ClassificationRequest.model_validate_json(message.body)
        except ValidationError as error:
            # Mensagem venenosa: reprocessar nunca vai dar certo.
            logger.error("payload inválido enviado para a DLQ: %s", error)
            await self._dead_letter(message, f"payload inválido: {error}")
            self._metrics.messages.labels("invalid").inc()
            return

        retries = retry_count(message.headers)
        is_last_attempt = retries >= self.max_retries
        import_id = request.import_id

        try:
            summary = await self._service.classify_import(request)
        except _TRANSIENT as error:
            reason = f"{type(error).__name__}: {error}"
            if is_last_attempt:
                await self._record_error(request, reason, final=True)
                await self._dead_letter(message, reason)
                self._metrics.messages.labels("dead_letter").inc()
                logger.error("importação %s: tentativas esgotadas, mensagem na DLQ", import_id)
            else:
                await self._record_error(request, reason, final=False)
                queue, delay_ms = await self._schedule_retry(message, retries + 1, reason)
                self._metrics.messages.labels("retry").inc()
                logger.warning(
                    "importação %s: retentativa %d/%d em %d ms (%s)",
                    import_id,
                    retries + 1,
                    self.max_retries,
                    delay_ms,
                    queue,
                )
            return
        except Exception as error:
            # Inesperado (ex.: chave do Gemini inválida, modelo inexistente). Corrigida a
            # causa, a mensagem pode ser reprocessada a partir da DLQ.
            reason = f"{type(error).__name__}: {error}"
            logger.exception("importação %s: falha inesperada, mensagem na DLQ", import_id)
            await self._record_error(request, reason, final=True)
            await self._dead_letter(message, reason)
            self._metrics.messages.labels("dead_letter").inc()
            return

        if summary is None:
            logger.warning("importação %s não existe; evento descartado", import_id)
            self._metrics.messages.labels("not_found").inc()
            return

        self._metrics.messages.labels(summary.status).inc()
        self._metrics.descriptions.labels("cache").inc(summary.cache_hits)
        self._metrics.descriptions.labels("llm").inc(
            summary.distinct_descriptions - summary.cache_hits
        )
        self._metrics.rows_needs_review.inc(summary.needs_review_rows)
        logger.info(
            "importação %s: %s, %d descrições distintas (%d do cache), %d chamadas ao LLM,"
            " %d transações classificadas, %d para revisão",
            import_id,
            summary.status,
            summary.distinct_descriptions,
            summary.cache_hits,
            summary.llm_calls,
            summary.classified_rows,
            summary.needs_review_rows,
        )

    async def _schedule_retry(
        self, message: Message, retry_number: int, reason: str
    ) -> tuple[str, int]:
        level = self._topology.retries[retry_number - 1]
        await self._republisher.republish(
            level.name,
            message,
            {
                **message.headers,
                RETRY_COUNT_HEADER: retry_number,
                "x-last-error": reason[:_MAX_HEADER_TEXT],
            },
        )
        return level.name, level.delay_ms

    async def _dead_letter(self, message: Message, reason: str) -> None:
        await self._republisher.republish(
            self._topology.dead_letter.name,
            message,
            {
                **message.headers,
                "x-dead-letter-reason": reason[:_MAX_HEADER_TEXT],
                "x-dead-lettered-at": datetime.now(UTC).isoformat(),
            },
        )

    async def _record_error(
        self, request: ClassificationRequest, reason: str, *, final: bool
    ) -> None:
        # Melhor esforço: se o banco estiver fora, o encaminhamento da mensagem ainda importa.
        try:
            await self._repo.record_error(request.import_id, reason, final=final)
        except Exception:
            logger.exception(
                "não foi possível registrar o erro da importação %s", request.import_id
            )


def retry_count(headers: Mapping[str, object]) -> int:
    value = headers.get(RETRY_COUNT_HEADER)
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0
