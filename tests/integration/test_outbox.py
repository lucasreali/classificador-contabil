import asyncio
import json
from collections.abc import Iterator

import aio_pika
import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import AsyncConnection
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from classificador.api.app import create_app
from classificador.config import Settings
from classificador.messaging.topology import build_topology, declare
from classificador.outbox.store import PendingEvent, PgOutboxStore

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("no_pending_events")]

QUEUE = "classifications-test"


def enqueue(database_url: str, count: int) -> None:
    with psycopg.connect(database_url) as conn, conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO outbox_events (event_type, payload) VALUES ('import.completed', %s)",
            [(Jsonb({"n": n}),) for n in range(count)],
        )


async def test_duas_replicas_publicam_cada_evento_exatamente_uma_vez(database_url: str) -> None:
    enqueue(database_url, 200)
    published_by: dict[int, list[str]] = {}

    async def replica(name: str, pool: AsyncConnectionPool[AsyncConnection]) -> None:
        store = PgOutboxStore(pool)

        async def publish(event: PendingEvent) -> None:
            await asyncio.sleep(0.001)  # publicação lenta: força as duas a trabalharem juntas
            published_by.setdefault(event.id, []).append(name)

        while (await store.publish_pending(10, publish)).published:
            pass

    async with AsyncConnectionPool(database_url, min_size=2, max_size=4, open=False) as pool:
        await asyncio.gather(replica("A", pool), replica("B", pool))

    assert len(published_by) == 200
    assert all(len(names) == 1 for names in published_by.values())
    by_replica = [names[0] for names in published_by.values()]
    # SKIP LOCKED: as duas trabalharam, cada uma em eventos diferentes.
    assert "A" in by_replica
    assert "B" in by_replica


async def test_falha_fica_registrada_e_o_evento_continua_pendente(database_url: str) -> None:
    enqueue(database_url, 3)

    async def publish(event: PendingEvent) -> None:
        if event.payload == {"n": 1}:
            raise ConnectionError("broker fora")

    async with AsyncConnectionPool(database_url, min_size=1, open=False) as pool:
        run = await PgOutboxStore(pool).publish_pending(10, publish)

    assert (run.published, run.failed) == (1, True)
    with psycopg.connect(database_url) as conn:
        rows = conn.execute(
            "SELECT published_at IS NOT NULL, attempts, last_error FROM outbox_events"
            " WHERE published_at IS NULL OR payload->>'n' = '0' ORDER BY id DESC LIMIT 3"
        ).fetchall()
    assert sorted(rows, key=lambda row: str(row)) == sorted(
        [(True, 1, None), (False, 1, "ConnectionError: broker fora"), (False, 0, None)],
        key=lambda row: str(row),
    )


def settings_for(database_url: str, rabbitmq_url: str) -> Settings:
    return Settings(
        database_url=database_url,  # type: ignore[arg-type]
        rabbitmq_url=rabbitmq_url,
        classification_queue=QUEUE,
        outbox_poll_interval_s=0.2,
        publish_timeout_s=2,
        _env_file=None,
    )


@pytest.fixture
def client(database_url: str, rabbitmq_url: str) -> Iterator[TestClient]:
    with TestClient(create_app(settings_for(database_url, rabbitmq_url))) as test_client:
        yield test_client


async def test_upload_chega_na_fila_de_classificacao(client: TestClient, rabbitmq_url: str) -> None:
    body = "date,description,amount\n2024-03-01,PAG*IFOOD,-45.90\n"

    import_id = client.post("/imports", content=body, headers={"content-type": "text/csv"}).json()[
        "id"
    ]

    connection = await aio_pika.connect(rabbitmq_url)
    async with connection:
        channel = await connection.channel()
        # Idempotente: quem chegar primeiro (teste ou relay) cria, com os mesmos argumentos.
        topology = build_topology(QUEUE, Settings.model_fields["retry_delays_ms"].default)
        await declare(channel, topology)
        queue = await channel.get_queue(QUEUE)
        message = None
        for _ in range(50):
            message = await queue.get(no_ack=True, fail=False)
            if message:
                break
            await asyncio.sleep(0.1)
    assert message is not None
    assert json.loads(message.body) == {"import_id": import_id, "ignore_cache": False}
    assert message.type == "import.completed"
    assert message.delivery_mode == aio_pika.DeliveryMode.PERSISTENT


def test_com_o_broker_fora_o_upload_funciona_e_o_evento_espera_no_outbox(
    database_url: str,
) -> None:
    # Porta sem ninguém escutando: a conexão é recusada na hora.
    settings = settings_for(database_url, "amqp://u:p@127.0.0.1:1/")
    body = "date,description,amount\n2024-03-01,Mercado,-10\n"

    with TestClient(create_app(settings)) as test_client:
        response = test_client.post("/imports", content=body, headers={"content-type": "text/csv"})
        import_id = response.json()["id"]
        last_error = None
        for _ in range(50):
            with psycopg.connect(database_url) as conn:
                row = conn.execute(
                    "SELECT published_at, attempts, last_error FROM outbox_events"
                    " WHERE payload->>'import_id' = %s",
                    (import_id,),
                ).fetchone()
            if row and row[2]:
                last_error = row
                break
            asyncio.run(asyncio.sleep(0.1))

    assert response.status_code == 201
    assert last_error is not None
    assert last_error[0] is None
    assert last_error[1] >= 1
