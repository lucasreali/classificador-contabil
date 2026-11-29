import psycopg
import pytest
from testcontainers.community.postgres import PostgresContainer

from classificador.db import migrate

pytestmark = pytest.mark.integration


@pytest.mark.parametrize(
    ("raw", "normalized"),
    [
        ("PAG*IFOOD", "pag ifood"),
        ("PAG*IFOOD 1234", "pag ifood"),
        ("  Uber   *Trip  ", "uber trip"),
        ("FARMÁCIA SÃO JOÃO", "farmacia sao joao"),
        ("farmácia são joão", "farmacia sao joao"),
        ("PIX ENVIADO 12/03 - JOÃO", "pix enviado joao"),
        ("Pão de Açúcar #0042", "pao de acucar"),
        ("IOF COMPRA INTERNACIONAL", "iof compra internacional"),
        ("1234 5678", ""),
    ],
)
def test_normalize_description(conn: psycopg.Connection, raw: str, normalized: str) -> None:
    row = conn.execute("SELECT normalize_description(%s)", (raw,)).fetchone()
    assert row == (normalized,)


def test_normalize_description_de_nulo_e_nulo(conn: psycopg.Connection) -> None:
    assert conn.execute("SELECT normalize_description(NULL)").fetchone() == (None,)


def test_categoria_fora_do_enum_e_recusada_pelo_banco(conn: psycopg.Connection) -> None:
    with pytest.raises(psycopg.errors.InvalidTextRepresentation):
        conn.execute(
            "INSERT INTO description_classifications"
            " (normalized_description, category, confidence, needs_review, prompt_version, model)"
            " VALUES ('x', 'viagem', 0.9, false, 'v1', 'm')"
        )


def test_confianca_fora_de_0_a_1_e_recusada(conn: psycopg.Connection) -> None:
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute(
            "INSERT INTO description_classifications"
            " (normalized_description, category, confidence, needs_review, prompt_version, model)"
            " VALUES ('x', 'lazer', 1.5, false, 'v1', 'm')"
        )


def test_apagar_importacao_apaga_transacoes_erros_e_estado(conn: psycopg.Connection) -> None:
    row = conn.execute(
        "INSERT INTO imports (total_rows, valid_rows, invalid_rows) VALUES (2, 1, 1) RETURNING id"
    ).fetchone()
    assert row is not None
    import_id = row[0]
    conn.execute(
        "INSERT INTO transactions (import_id, row_number, occurred_on, description, amount_cents)"
        " VALUES (%s, 1, '2024-03-01', 'Mercado', -1000)",
        (import_id,),
    )
    conn.execute(
        "INSERT INTO import_errors (import_id, row_number, field, value, reason)"
        " VALUES (%s, 2, 'date', 'x', 'data inválida')",
        (import_id,),
    )
    conn.execute("INSERT INTO import_classifications (import_id) VALUES (%s)", (import_id,))

    conn.execute("DELETE FROM imports WHERE id = %s", (import_id,))

    for table in ("transactions", "import_errors", "import_classifications"):
        count = conn.execute(
            f"SELECT count(*) FROM {table} WHERE import_id = %s",  # noqa: S608
            (import_id,),
        ).fetchone()
        assert count == (0,), table


def test_downgrade_e_upgrade_de_novo_funcionam(postgres: PostgresContainer) -> None:
    """Num banco à parte, para não desfazer o schema que os outros testes usam."""
    with psycopg.connect(postgres.get_connection_url(), autocommit=True) as admin:
        admin.execute("DROP DATABASE IF EXISTS roundtrip")
        admin.execute("CREATE DATABASE roundtrip")
    url = postgres.get_connection_url().rsplit("/", 1)[0] + "/roundtrip"

    migrate.upgrade(url)
    migrate.downgrade(url)
    with psycopg.connect(url) as conn:
        tables = conn.execute(
            "SELECT count(*) FROM pg_tables WHERE schemaname = 'public'"
            " AND tablename <> 'alembic_version'"
        ).fetchone()
        assert tables == (0,)
    migrate.upgrade(url)
