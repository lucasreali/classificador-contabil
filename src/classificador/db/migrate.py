"""Aplica as migrações (Alembic). Usado pelo container `migrate` e pelos testes de integração."""

import sys
from pathlib import Path

from alembic import command
from alembic.config import Config

MIGRATIONS_DIR = Path(__file__).parent / "migrations"


def alembic_config(database_url: str) -> Config:
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS_DIR))
    # SQLAlchemy só é usado pelo Alembic; o driver é o mesmo psycopg 3 da aplicação.
    config.set_main_option("sqlalchemy.url", sqlalchemy_url(database_url))
    return config


def sqlalchemy_url(database_url: str) -> str:
    scheme, rest = database_url.split("://", 1)
    if scheme not in ("postgres", "postgresql", "postgresql+psycopg"):
        raise ValueError(f"DATABASE_URL precisa ser PostgreSQL, veio {scheme!r}")
    # `%` é interpolação no ConfigParser do Alembic: senhas com % precisam de escape.
    return f"postgresql+psycopg://{rest}".replace("%", "%%")


def upgrade(database_url: str, revision: str = "head") -> None:
    command.upgrade(alembic_config(database_url), revision)


def downgrade(database_url: str, revision: str = "base") -> None:
    command.downgrade(alembic_config(database_url), revision)


def main() -> None:
    from classificador.config import Settings

    upgrade(str(Settings().database_url))
    print("Migrações aplicadas.", file=sys.stderr)


if __name__ == "__main__":
    main()
