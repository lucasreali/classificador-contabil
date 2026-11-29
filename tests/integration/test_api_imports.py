from collections.abc import Iterator

import psycopg
import pytest
from fastapi.testclient import TestClient

from classificador.api.app import create_app
from classificador.config import Settings

pytestmark = pytest.mark.integration

CSV = {"content-type": "text/csv"}


@pytest.fixture
def client(database_url: str) -> Iterator[TestClient]:
    settings = Settings(
        database_url=database_url,  # type: ignore[arg-type]
        # Porta sem broker: estes testes não dependem do RabbitMQ (o evento fica no outbox).
        rabbitmq_url="amqp://u:p@127.0.0.1:1/",
        max_stored_errors=3,
        _env_file=None,
    )
    with TestClient(create_app(settings)) as test_client:
        yield test_client


def count(database_url: str, sql: str, *params: object) -> int:
    with psycopg.connect(database_url) as conn:
        row = conn.execute(sql, params).fetchone()
        assert row is not None
        return int(row[0])


def test_upload_grava_transacoes_estado_e_evento_no_outbox(
    client: TestClient, database_url: str
) -> None:
    body = (
        "external_id;date;description;amount\n"
        'TX-1;01/03/2024;"PAG*IFOOD; SP";-45,90\n'
        "TX-2;2024-03-02;Uber *Trip;-1.234,56\n"
        "TX-3;2024-02-30;Data ruim;1\n"
    )

    response = client.post("/imports", content=body, headers=CSV)

    assert response.status_code == 201
    import_id = response.json()["id"]
    with psycopg.connect(database_url) as conn:
        stored = conn.execute(
            "SELECT row_number, external_id, occurred_on::text, description, amount_cents,"
            " category FROM transactions WHERE import_id = %s ORDER BY row_number",
            (import_id,),
        ).fetchall()
        event = conn.execute(
            "SELECT event_type, payload, published_at FROM outbox_events"
            " WHERE payload->>'import_id' = %s",
            (import_id,),
        ).fetchone()
        classification = conn.execute(
            "SELECT status::text FROM import_classifications WHERE import_id = %s", (import_id,)
        ).fetchone()
    assert stored == [
        (1, "TX-1", "2024-03-01", "PAG*IFOOD; SP", -4590, None),
        (2, "TX-2", "2024-03-02", "Uber *Trip", -123456, None),
    ]
    assert event == (
        "import.completed",
        {"import_id": import_id, "ignore_cache": False},
        None,
    )
    assert classification == ("pending",)
    assert client.get(f"/imports/{import_id}").json()["invalid_rows"] == 1


def test_conta_todos_os_erros_mas_guarda_so_os_primeiros(
    client: TestClient, database_url: str
) -> None:
    body = "date,description,amount\n" + "2024-02-30,,x\n" * 5

    import_id = client.post("/imports", content=body, headers=CSV).json()["id"]

    errors = client.get(f"/imports/{import_id}/errors").json()
    assert errors["invalid_rows"] == 5
    assert len(errors["items"]) == 3
    assert (
        count(database_url, "SELECT count(*) FROM import_errors WHERE import_id = %s", import_id)
        == 3
    )


def test_arquivo_que_quebra_no_meio_nao_deixa_nada_gravado(
    client: TestClient, database_url: str
) -> None:
    before = count(database_url, "SELECT count(*) FROM imports")
    # 2.000 linhas boas já foram para o COPY quando o parser encontra a aspa aberta.
    body = "date,description,amount\n" + "2024-03-01,ok,1\n" * 2_000 + '2024-03-01,"aberta,1\n'

    response = client.post("/imports", content=body, headers=CSV)

    assert response.status_code == 422
    assert count(database_url, "SELECT count(*) FROM imports") == before
    assert (
        count(
            database_url,
            "SELECT count(*) FROM outbox_events WHERE payload->>'import_id'"
            " NOT IN (SELECT id::text FROM imports)",
        )
        == 0
    )


def test_health_com_banco(client: TestClient) -> None:
    assert client.get("/health").json() == {"status": "ok"}
