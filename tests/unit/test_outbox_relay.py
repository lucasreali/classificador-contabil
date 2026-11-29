import asyncio

from classificador.messaging.publisher import EventPublisher
from classificador.outbox.relay import OutboxRelay
from classificador.outbox.store import OutboxRun, OutboxStore, PendingEvent, Publish


class InMemoryOutboxStore(OutboxStore):
    """Mesma semântica do Postgres: para na primeira falha e mantém o evento pendente."""

    def __init__(self, count: int) -> None:
        self.pending = [PendingEvent(n, "import.completed", {"n": n}) for n in range(1, count + 1)]
        self.runs = 0
        self.fail_with: Exception | None = None

    async def publish_pending(self, limit: int, publish: Publish) -> OutboxRun:
        self.runs += 1
        if self.fail_with:
            raise self.fail_with
        published = 0
        for event in list(self.pending[:limit]):
            try:
                await publish(event)
            except Exception:
                return OutboxRun(published, failed=True)
            self.pending.remove(event)
            published += 1
        return OutboxRun(published, failed=False)


class FakePublisher(EventPublisher):
    def __init__(self) -> None:
        self.sent: list[tuple[str, object, str]] = []
        self.fail_on_call: int | None = None
        self.calls = 0

    async def publish(self, event_type: str, payload: object, message_id: str) -> None:
        self.calls += 1
        if self.calls == self.fail_on_call:
            raise ConnectionError("broker fora")
        self.sent.append((event_type, payload, message_id))


def relay_for(store: OutboxStore, publisher: EventPublisher, batch_size: int = 2) -> OutboxRelay:
    return OutboxRelay(store, publisher, poll_interval_s=60, batch_size=batch_size)


async def test_publica_todos_em_ordem_lote_a_lote() -> None:
    store, publisher = InMemoryOutboxStore(5), FakePublisher()

    published = await relay_for(store, publisher).drain()

    assert published == 5
    assert [message_id for _, _, message_id in publisher.sent] == ["1", "2", "3", "4", "5"]
    assert store.runs == 3


async def test_para_na_primeira_falha_e_retoma_no_proximo_ciclo() -> None:
    store, publisher = InMemoryOutboxStore(4), FakePublisher()
    publisher.fail_on_call = 2
    relay = relay_for(store, publisher, batch_size=10)

    assert await relay.drain() == 1
    assert [event.id for event in store.pending] == [2, 3, 4]
    assert await relay.drain() == 3
    assert store.pending == []


async def test_erro_do_banco_nao_derruba_o_relay() -> None:
    store = InMemoryOutboxStore(1)
    store.fail_with = ConnectionError("ECONNREFUSED")

    assert await relay_for(store, FakePublisher()).drain() == 0


async def test_notify_acorda_o_laco_sem_esperar_o_polling() -> None:
    store, publisher = InMemoryOutboxStore(0), FakePublisher()
    relay = relay_for(store, publisher)
    relay.start()
    await asyncio.sleep(0.01)  # primeira rodada, com o outbox vazio

    store.pending.append(PendingEvent(7, "import.completed", {"n": 7}))
    relay.notify()
    for _ in range(100):
        if publisher.sent:
            break
        await asyncio.sleep(0.01)
    await relay.stop()

    assert publisher.sent == [("import.completed", {"n": 7}, "7")]
