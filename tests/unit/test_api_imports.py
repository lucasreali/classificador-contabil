from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from classificador.api.app import create_app
from classificador.config import Settings

from .fakes import InMemoryImportRepository

CSV = "text/csv"


@pytest.fixture
def repo() -> InMemoryImportRepository:
    return InMemoryImportRepository()


@pytest.fixture
def client(repo: InMemoryImportRepository) -> Iterator[TestClient]:
    settings = Settings(
        database_url="postgresql://u:p@localhost/db",  # type: ignore[arg-type]
        rabbitmq_url="amqp://u:p@localhost",
        max_upload_bytes=200,
        _env_file=None,
    )
    with TestClient(create_app(settings, repository=repo)) as test_client:
        yield test_client


def test_upload_grava_e_devolve_os_contadores(
    client: TestClient, repo: InMemoryImportRepository
) -> None:
    body = "date,description,amount\n2024-03-01,PAG*IFOOD,-45.90\n2024-02-30,x,1\n"

    response = client.post(
        "/imports?filename=marco.csv", content=body, headers={"content-type": CSV}
    )

    assert response.status_code == 201
    data = response.json()
    assert data["total_rows"] == 2
    assert data["valid_rows"] == 1
    assert data["invalid_rows"] == 1
    assert data["original_filename"] == "marco.csv"
    assert data["classification"]["status"] == "pending"
    assert response.headers["location"] == f"/imports/{data['id']}"
    assert len(repo.records) == 1


def test_consulta_e_erros_da_importacao(client: TestClient) -> None:
    created = client.post(
        "/imports",
        content="date,description,amount\n2024-02-30,x,1\n",
        headers={"content-type": "text/csv; charset=utf-8"},
    ).json()

    assert client.get(f"/imports/{created['id']}").json()["id"] == created["id"]
    errors = client.get(f"/imports/{created['id']}/errors").json()
    assert errors["invalid_rows"] == 1
    assert errors["items"][0]["field"] == "date"


@pytest.mark.parametrize(
    ("body", "content_type", "status"),
    [
        ("a,b\n", "application/json", 415),
        ("", CSV, 400),
        ("date,description,amount\n" + "2024-03-01,a,1\n" * 20, CSV, 413),
        ("date,amount\n2024-03-01,1\n", CSV, 422),
        ('date,description,amount\n2024-03-01,"aberta,1\n', CSV, 422),
    ],
)
def test_upload_recusado_nao_grava_nada(
    client: TestClient,
    repo: InMemoryImportRepository,
    body: str,
    content_type: str,
    status: int,
) -> None:
    response = client.post("/imports", content=body, headers={"content-type": content_type})

    assert response.status_code == status
    assert repo.records == {}


def test_upload_que_nao_e_utf8_explica_o_motivo(client: TestClient) -> None:
    body = "date,description,amount\n2024-03-01,Farmácia,1\n".encode("latin-1")

    response = client.post("/imports", content=body, headers={"content-type": CSV})

    assert response.status_code == 422
    assert "UTF-8" in response.json()["detail"]


def test_importacao_inexistente(client: TestClient) -> None:
    missing = "00000000-0000-0000-0000-000000000000"
    assert client.get(f"/imports/{missing}").status_code == 404
    assert client.get(f"/imports/{missing}/errors").status_code == 404
    assert client.get("/imports/nao-e-uuid").status_code == 422


def test_health_sem_banco_nos_testes(client: TestClient) -> None:
    assert client.get("/health").json() == {"status": "ok"}


def test_reclassificacao(client: TestClient, repo: InMemoryImportRepository) -> None:
    created = client.post(
        "/imports",
        content="date,description,amount\n2024-03-01,a,1\n",
        headers={"content-type": CSV},
    ).json()

    response = client.post(f"/imports/{created['id']}/reclassify?ignore_cache=true")

    assert response.status_code == 202
    assert [(str(i), flag) for i, flag in repo.reclassifications] == [(created["id"], True)]
    missing = "00000000-0000-0000-0000-000000000000"
    assert client.post(f"/imports/{missing}/reclassify").status_code == 404
