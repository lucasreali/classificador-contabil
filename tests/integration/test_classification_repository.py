import io
from collections.abc import AsyncIterator
from uuid import UUID

import psycopg
import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from classificador.classification.model import DescriptionToClassify, RawLabel
from classificador.classification.pg_repository import PgClassificationRepository
from classificador.classification.service import ClassificationService
from classificador.domain.events import ClassificationRequest
from classificador.imports.csv_reader import read_rows
from classificador.imports.pg_repository import PgImportRepository
from tests.unit.classification_fakes import FakeLlm

pytestmark = pytest.mark.integration

ANSWERS = {
    "pag ifood": ("alimentacao", 0.97),
    "uber trip": ("transporte", 0.93),
    "pix recebido maria silva": ("transferencias", 0.9),
    "salario acme ltda": ("salario_receitas", 0.95),
    "loja xyz": ("compras", 0.4),  # pouca confiança: outros + revisão
}


def answer(item: DescriptionToClassify) -> RawLabel | None:
    found = ANSWERS.get(item.normalized)
    return RawLabel(0, *found) if found else None


@pytest.fixture
async def pool(database_url: str) -> AsyncIterator[AsyncConnectionPool[AsyncConnection]]:
    async with AsyncConnectionPool(database_url, min_size=1, max_size=4, open=False) as p:
        yield p


async def upload(pool: AsyncConnectionPool[AsyncConnection], csv_body: str) -> UUID:
    record = await PgImportRepository(pool, 100).save("t.csv", read_rows(io.StringIO(csv_body)))
    return record.id


def service(
    repo: PgClassificationRepository, llm: FakeLlm, batch_size: int = 2
) -> ClassificationService:
    return ClassificationService(
        repo, llm, batch_size=batch_size, max_calls_per_import=100, min_confidence=0.6
    )


NOISY = """date,description,amount
2024-03-01,PAG*IFOOD 1234,-45.90
2024-03-02,pag*ifood   9876,-30.00
2024-03-02,UBER *TRIP,-22.10
2024-03-05,PIX RECEBIDO MARIA SILVA,500.00
2024-03-05,SALARIO ACME LTDA,7500.00
2024-03-06,LOJA XYZ,-10.00
2024-03-07,123456,-1.00
"""


async def test_fluxo_completo_com_descricoes_ruidosas(
    pool: AsyncConnectionPool[AsyncConnection], database_url: str
) -> None:
    import_id = await upload(pool, NOISY)
    repo = PgClassificationRepository(pool, apply_batch_rows=2)
    llm = FakeLlm(answer)

    summary = await service(repo, llm).classify_import(ClassificationRequest(import_id=import_id))

    assert summary is not None
    # 7 linhas, 6 descrições distintas depois da normalização; a só-números não vai ao LLM.
    sent = sorted(d for batch in llm.batches for d in batch)
    assert "pag ifood" in sent
    assert sent.count("pag ifood") == 1
    assert "" not in sent
    assert (summary.status, summary.classified_rows, summary.needs_review_rows) == (
        "completed",
        7,
        2,
    )
    with psycopg.connect(database_url) as conn:
        rows = conn.execute(
            "SELECT description, category::text, needs_review FROM transactions"
            " WHERE import_id = %s ORDER BY row_number",
            (import_id,),
        ).fetchall()
        state = conn.execute(
            "SELECT status::text, llm_calls, distinct_descriptions, model FROM"
            " import_classifications WHERE import_id = %s",
            (import_id,),
        ).fetchone()
    assert rows == [
        ("PAG*IFOOD 1234", "alimentacao", False),
        ("pag*ifood 9876", "alimentacao", False),
        ("UBER *TRIP", "transporte", False),
        ("PIX RECEBIDO MARIA SILVA", "transferencias", False),
        ("SALARIO ACME LTDA", "salario_receitas", False),
        ("LOJA XYZ", "outros", True),
        ("123456", "outros", True),
    ]
    assert state == ("completed", len(llm.batches), 6, "fake-llm")


async def test_direcao_vem_do_sinal_dos_valores(pool: AsyncConnectionPool[AsyncConnection]) -> None:
    import_id = await upload(
        pool,
        "date,description,amount\n2024-03-01,ESTORNO X,-1\n2024-03-02,ESTORNO X,1\n"
        "2024-03-02,CREDITO Y,5\n",
    )

    work = await PgClassificationRepository(pool, 10).pending(import_id, "vz", False)

    assert {(d.normalized, d.direction) for d in work.to_classify} >= {
        ("estorno x", "misto"),
        ("credito y", "credito"),
    }


async def test_aplicar_de_novo_nao_reescreve_linhas(
    pool: AsyncConnectionPool[AsyncConnection], database_url: str
) -> None:
    body = "date,description,amount\n" + "2024-03-01,UBER *TRIP,-1\n" * 500
    import_id = await upload(pool, body)
    repo = PgClassificationRepository(pool, apply_batch_rows=97)
    await service(repo, FakeLlm(answer)).classify_import(ClassificationRequest(import_id=import_id))

    def versions() -> list[str]:
        with psycopg.connect(database_url) as conn:
            return [
                row[0]
                for row in conn.execute(
                    "SELECT xmin::text FROM transactions WHERE import_id = %s ORDER BY id",
                    (import_id,),
                ).fetchall()
            ]

    before = versions()
    counts = await repo.apply(import_id)

    assert counts.classified_rows == 500
    # xmin é a transação que gravou a versão atual da linha: igual = nada foi reescrito.
    assert versions() == before


async def test_segunda_importacao_usa_o_cache_e_reclassificacao_o_ignora(
    pool: AsyncConnectionPool[AsyncConnection], database_url: str
) -> None:
    repo = PgClassificationRepository(pool, 1_000)
    first = await upload(pool, "date,description,amount\n2024-03-01,UBER *TRIP,-1\n")
    await service(repo, FakeLlm(answer)).classify_import(ClassificationRequest(import_id=first))

    second = await upload(pool, "date,description,amount\n2024-04-01,Uber  *Trip 77,-9\n")
    llm = FakeLlm(answer)
    summary = await service(repo, llm).classify_import(ClassificationRequest(import_id=second))
    assert summary is not None
    assert (llm.batches, summary.cache_hits) == ([], 1)

    with psycopg.connect(database_url) as conn:
        conn.execute(
            "UPDATE import_classifications SET requested_at = now(), llm_calls = 0"
            " WHERE import_id = %s",
            (second,),
        )
    forced = await service(repo, llm).classify_import(
        ClassificationRequest(import_id=second, ignore_cache=True)
    )
    assert forced is not None
    assert (llm.batches, forced.cache_hits) == ([["uber trip"]], 0)


async def test_erro_final_marca_failed(
    pool: AsyncConnectionPool[AsyncConnection], database_url: str
) -> None:
    import_id = await upload(pool, "date,description,amount\n2024-03-01,X,-1\n")
    repo = PgClassificationRepository(pool, 10)

    await repo.claim(import_id)
    await repo.record_error(import_id, "429 cota esgotada", final=False)
    with psycopg.connect(database_url) as conn:
        mid = conn.execute(
            "SELECT status::text, error_message FROM import_classifications WHERE import_id = %s",
            (import_id,),
        ).fetchone()
    await repo.record_error(import_id, "429 cota esgotada", final=True)
    with psycopg.connect(database_url) as conn:
        end = conn.execute(
            "SELECT status::text, finished_at IS NOT NULL FROM import_classifications"
            " WHERE import_id = %s",
            (import_id,),
        ).fetchone()

    assert mid == ("running", "429 cota esgotada")
    assert end == ("failed", True)


async def test_importacao_inexistente(pool: AsyncConnectionPool[AsyncConnection]) -> None:
    repo = PgClassificationRepository(pool, 10)
    assert await repo.claim(UUID(int=0)) is None
