from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

MAX_ERROR_LENGTH = 1_000


@dataclass(frozen=True, slots=True)
class PendingEvent:
    id: int
    event_type: str
    payload: object


@dataclass(frozen=True, slots=True)
class OutboxRun:
    published: int
    # A publicação de um evento falhou: o ciclo parou para não insistir com o broker fora.
    failed: bool


Publish = Callable[[PendingEvent], Awaitable[None]]


class OutboxStore(ABC):
    @abstractmethod
    async def publish_pending(self, limit: int, publish: Publish) -> OutboxRun:
        """Trava até `limit` eventos pendentes (sem bloquear outras réplicas, que pegam
        outros), chama `publish` em ordem e marca cada um como publicado. Na primeira
        falha, registra o erro naquele evento e para."""


class PgOutboxStore(OutboxStore):
    def __init__(self, pool: AsyncConnectionPool[AsyncConnection]) -> None:
        self._pool = pool

    async def publish_pending(self, limit: int, publish: Publish) -> OutboxRun:
        async with self._pool.connection() as conn, conn.transaction():
            # FOR UPDATE SKIP LOCKED: cada réplica da api trava um lote diferente; nenhuma
            # espera a outra e nenhum evento é publicado por duas ao mesmo tempo.
            cur = await conn.execute(
                "SELECT id, event_type, payload FROM outbox_events"
                " WHERE published_at IS NULL ORDER BY id LIMIT %s FOR UPDATE SKIP LOCKED",
                (limit,),
            )
            events = [PendingEvent(*row) for row in await cur.fetchall()]
            published = 0
            for event in events:
                try:
                    await publish(event)
                except Exception as error:
                    await conn.execute(
                        "UPDATE outbox_events SET attempts = attempts + 1, last_error = %s"
                        " WHERE id = %s",
                        (f"{type(error).__name__}: {error}"[:MAX_ERROR_LENGTH], event.id),
                    )
                    return OutboxRun(published, failed=True)
                await conn.execute(
                    "UPDATE outbox_events SET published_at = now(), attempts = attempts + 1"
                    " WHERE id = %s",
                    (event.id,),
                )
                published += 1
            return OutboxRun(published, failed=False)
