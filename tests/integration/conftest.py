from collections.abc import Iterator

import psycopg
import pytest
from testcontainers.community.postgres import PostgresContainer

from classificador.db import migrate

POSTGRES_IMAGE = "postgres:18-alpine"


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
