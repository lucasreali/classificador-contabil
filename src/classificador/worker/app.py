import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import aio_pika
from aio_pika.abc import AbstractChannel
from fastapi import FastAPI, Request, Response, status
from fastapi.responses import JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from classificador.classification.gemini import GeminiClassifier
from classificador.classification.pg_repository import PgClassificationRepository
from classificador.classification.ports import LlmClassifier
from classificador.classification.service import ClassificationService
from classificador.config import Settings
from classificador.messaging.topology import build_topology, declare
from classificador.worker.handler import ClassificationHandler, Message, Republisher
from classificador.worker.metrics import InstrumentedLlm, WorkerMetrics

logger = logging.getLogger(__name__)


class AioPikaRepublisher(Republisher):
    def __init__(self, channel: AbstractChannel) -> None:
        self._channel = channel

    async def republish(self, queue: str, message: Message, headers: dict[str, object]) -> None:
        # Canal com publisher confirms: o await só volta com o ack do broker.
        await self._channel.default_exchange.publish(
            aio_pika.Message(
                body=message.body,
                headers=headers,  # type: ignore[arg-type]
                content_type="application/json",
                delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
                type=message.type,
            ),
            routing_key=queue,
            mandatory=True,
        )


def create_worker_app(settings: Settings, *, llm: LlmClassifier | None = None) -> FastAPI:
    """`llm` substitui o Gemini nos testes de integração."""
    metrics = WorkerMetrics()
    topology = build_topology(settings.classification_queue, settings.retry_delays_ms)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.consuming = False
        app.state.pool = None
        api_key = settings.gemini_api_key
        if llm is None and (api_key is None or not settings.classification_enabled):
            # Sobe mesmo assim: health e métricas respondem, e os pedidos esperam na fila
            # (sem consumir, nada se perde) até o worker subir com a chave.
            logger.warning(
                "GEMINI_API_KEY não configurada: o worker não vai consumir nem classificar;"
                " os pedidos ficam na fila %s",
                settings.classification_queue,
            )
            yield
            return

        inner = llm or GeminiClassifier.create(
            api_key=api_key.get_secret_value() if api_key else "",
            model=settings.gemini_model,
            requests_per_minute=settings.gemini_requests_per_minute,
            timeout_s=settings.gemini_timeout_s,
        )
        pool: AsyncConnectionPool[AsyncConnection] = AsyncConnectionPool(
            str(settings.database_url), min_size=1, max_size=4, open=False
        )
        await pool.open()
        app.state.pool = pool
        repository = PgClassificationRepository(pool, settings.apply_batch_rows)
        service = ClassificationService(
            repository,
            InstrumentedLlm(inner, metrics),
            batch_size=settings.classification_batch_size,
            max_calls_per_import=settings.max_llm_calls_per_import,
            min_confidence=settings.min_confidence,
        )

        # Consumidor de longa duração: connect_robust reconecta e volta a consumir se o
        # broker reiniciar.
        connection = await aio_pika.connect_robust(settings.rabbitmq_url)
        try:
            channel = await connection.channel(publisher_confirms=True)
            # Uma importação por vez por worker: escala-se subindo mais workers.
            await channel.set_qos(prefetch_count=1)
            await declare(channel, topology)
            queue = await channel.get_queue(topology.main.name)
            handler = ClassificationHandler(
                service, repository, AioPikaRepublisher(channel), topology, metrics
            )
            consumer_tag = await queue.consume(handler.handle, no_ack=False)
            app.state.consuming = True
            logger.info(
                "consumindo %s com o modelo %s (prompt %s)",
                topology.main.name,
                inner.model,
                inner.prompt_version,
            )
            yield
            await queue.cancel(consumer_tag)
        finally:
            app.state.consuming = False
            await connection.close()
            await pool.close()

    app = FastAPI(title="Classificador contábil: worker", lifespan=lifespan)

    @app.get("/health")
    async def health(request: Request) -> JSONResponse:
        consuming: bool = request.app.state.consuming
        pool: AsyncConnectionPool[AsyncConnection] | None = request.app.state.pool
        if pool is not None:
            try:
                async with pool.connection(timeout=2) as conn:
                    await conn.execute("SELECT 1")
            except Exception as error:
                return JSONResponse(
                    {"status": "unavailable", "database": str(error)},
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                )
        return JSONResponse(
            {
                # degraded: o processo está bem, mas sem chave não classifica.
                "status": "ok" if consuming else "degraded",
                "classification": "enabled" if consuming else "disabled",
                "consuming": consuming,
            }
        )

    @app.get("/metrics")
    async def prometheus_metrics() -> Response:
        return Response(generate_latest(metrics.registry), media_type=CONTENT_TYPE_LATEST)

    return app
