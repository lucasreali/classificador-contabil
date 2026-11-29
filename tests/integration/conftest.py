from collections.abc import Iterator

import psycopg
import pytest
from testcontainers.community.postgres import PostgresContainer
from testcontainers.community.rabbitmq import RabbitMqContainer

from classificador.db import migrate

POSTGRES_IMAGE = "postgres:18-alpine"
RABBITMQ_IMAGE = "rabbitmq:4-alpine"


@pytest.fixture(scope="session")
def postgres() -> Iterator[PostgresContainer]:
    with PostgresContainer(POSTGRES_IMAGE, driver=None) as container:
        yield container


@pytest.fixture(scope="session")
def database_url(postgres: PostgresContainer) -> str:
    """Banco com todas as migrações aplicadas, compartilhado pela sessão de testes."""
    url = postgres.get_connection_url()
    migrate.upgrade(url)
    return url


@pytest.fixture
def conn(database_url: str) -> Iterator[psycopg.Connection]:
    """Conexão cujo trabalho é desfeito no fim de cada teste."""
    with psycopg.connect(database_url) as connection:
        yield connection
        connection.rollback()


@pytest.fixture(scope="session")
def rabbitmq_url() -> Iterator[str]:
    # Usuário próprio: o "guest" do RabbitMQ só aceita conexões de localhost, e a conexão
    # chega ao container pelo gateway do Docker.
    with RabbitMqContainer(RABBITMQ_IMAGE, username="test", password="test") as container:
        host = container.get_container_host_ip()
        port = container.get_exposed_port(5672)
        yield f"amqp://test:test@{host}:{port}/"


@pytest.fixture
def no_pending_events(database_url: str) -> None:
    """Outros testes deixam eventos pendentes no outbox compartilhado: marca como publicados
    para cada teste de outbox enxergar só os seus."""
    with psycopg.connect(database_url) as connection:
        connection.execute(
            "UPDATE outbox_events SET published_at = now() WHERE published_at IS NULL"
        )
