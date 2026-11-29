import asyncio
import contextlib
import json
import logging

from classificador.messaging.publisher import EventPublisher
from classificador.outbox.store import OutboxStore, PendingEvent

logger = logging.getLogger(__name__)


class OutboxRelay:
    """Publica os eventos do outbox. Um laço só por processo, acordado de dois jeitos:
    - `notify()`, chamado logo após o commit de um upload: latência mínima no caminho feliz;
    - timeout de `poll_interval_s`: pega o que ficou para trás (broker fora, api reiniciada).
    Como é um laço só, duas rodadas nunca se sobrepõem no mesmo processo; entre réplicas,
    quem impede publicação dupla é o SKIP LOCKED do store.
    """

    def __init__(
        self,
        store: OutboxStore,
        publisher: EventPublisher,
        *,
        poll_interval_s: float,
        batch_size: int,
    ) -> None:
        self._store = store
        self._publisher = publisher
        self._poll_interval_s = poll_interval_s
        self._batch_size = batch_size
        self._wakeup = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name="outbox-relay")

    def notify(self) -> None:
        self._wakeup.set()

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def drain(self) -> int:
        """Publica até esvaziar o outbox ou até uma falha. Devolve quantos publicou."""
        total = 0
        try:
            while True:
                run = await self._store.publish_pending(self._batch_size, self._publish)
                total += run.published
                if run.failed:
                    logger.warning("falha ao publicar evento do outbox; tenta no próximo ciclo")
                    return total
                if run.published < self._batch_size:
                    return total
        except Exception:
            # Ex.: banco fora do ar. O próximo ciclo tenta de novo.
            logger.exception("ciclo do outbox falhou")
            return total

    async def _run(self) -> None:
        while True:
            await self.drain()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wakeup.wait(), timeout=self._poll_interval_s)
            # Limpa antes do próximo drain: um notify que chegue durante ele não se perde,
            # porque o evento correspondente já está commitado e o drain o encontra.
            self._wakeup.clear()

    async def _publish(self, event: PendingEvent) -> None:
        payload = json.loads(event.payload) if isinstance(event.payload, str) else event.payload
        await self._publisher.publish(event.event_type, payload, message_id=str(event.id))
