"""Fluxo completo com api e worker de verdade, Postgres e RabbitMQ reais. Só o LLM é falso."""

import asyncio
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from typing import Any
from uuid import uuid4

import aio_pika
import psycopg
import pytest
from fastapi.testclient import TestClient

from classificador.api.app import create_app
from classificador.classification.model import DescriptionToClassify, RawLabel
from classificador.classification.ports import LlmClassifier, LlmUnavailableError
from classificador.config import Settings
from classificador.worker.app import create_worker_app
from tests.unit.classification_fakes import FakeLlm

pytestmark = pytest.mark.integration

CSV = {"content-type": "text/csv"}
BODY = """date,description,amount
2024-03-01,PAG*IFOOD 1234,-45.90
2024-03-02,PAG*IFOOD 9876,-30.00
2024-03-03,UBER *TRIP,-22.10
"""


def answer(item: DescriptionToClassify) -> RawLabel:
    category = {"pag ifood": "alimentacao", "uber trip": "transporte"}[item.normalized]
    return RawLabel(0, category, 0.95)


def fresh_llm() -> FakeLlm:
    """Versão de prompt única: o cache é global e outros testes já classificaram estas
    descrições; sem isso, o LLM nem seria chamado e o resultado dependeria da ordem."""
    return FakeLlm(answer, version=f"v-{uuid4().hex[:8]}")


class AlwaysDown(FakeLlm):
    async def classify(self, batch: Sequence[DescriptionToClassify]) -> list[RawLabel]:
        self.batches.append([item.normalized for item in batch])
        raise LlmUnavailableError("429 cota esgotada")


def settings(database_url: str, rabbitmq_url: str, queue: str, **extra: Any) -> Settings:
    return Settings(
        database_url=database_url,  # type: ignore[arg-type]
        rabbitmq_url=rabbitmq_url,
        classification_queue=queue,
        retry_delays_ms=(100, 200),
        outbox_poll_interval_s=0.2,
        _env_file=None,
        **extra,
    )


@contextmanager
def stack(
    database_url: str, rabbitmq_url: str, llm: LlmClassifier | None, **extra: Any
) -> Iterator[tuple[TestClient, TestClient, str]]:
    queue = f"classifications-{uuid4().hex[:8]}"  # filas próprias: testes isolados
    config = settings(database_url, rabbitmq_url, queue, **extra)
    with (
        TestClient(create_app(config)) as api,
        TestClient(create_worker_app(config, llm=llm)) as worker,
    ):
        yield api, worker, queue


def wait_for_status(api: TestClient, import_id: str, *statuses: str) -> dict[str, Any]:
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        data: dict[str, Any] = api.get(f"/imports/{import_id}").json()
        if data["classification"]["status"] in statuses:
            return data
        time.sleep(0.1)
    raise AssertionError(f"classificação não chegou a {statuses}: {data}")


def categories(database_url: str, import_id: str) -> list[tuple[str, str | None]]:
    with psycopg.connect(database_url) as conn:
        return conn.execute(
            "SELECT description, category::text FROM transactions WHERE import_id = %s"
            " ORDER BY row_number",
            (import_id,),
        ).fetchall()


def test_upload_e_classificado_pelo_worker(database_url: str, rabbitmq_url: str) -> None:
    llm = fresh_llm()
    with stack(database_url, rabbitmq_url, llm) as (api, worker, _):
        import_id = api.post("/imports", content=BODY, headers=CSV).json()["id"]
        data = wait_for_status(api, import_id, "completed")
        metrics = worker.get("/metrics").text

    assert data["classification"]["distinct_descriptions"] == 2
    assert data["classification"]["llm_calls"] == 1
    assert data["classification"]["classified_rows"] == 3
    assert categories(database_url, import_id) == [
        ("PAG*IFOOD 1234", "alimentacao"),
        ("PAG*IFOOD 9876", "alimentacao"),
        ("UBER *TRIP", "transporte"),
    ]
    assert 'classifier_messages_total{outcome="completed"} 1.0' in metrics
    assert 'classifier_llm_calls_total{result="ok"} 1.0' in metrics


def test_reclassificacao_forcada_pergunta_de_novo(database_url: str, rabbitmq_url: str) -> None:
    llm = fresh_llm()
    with stack(database_url, rabbitmq_url, llm) as (api, _, _):
        import_id = api.post("/imports", content=BODY, headers=CSV).json()["id"]
        wait_for_status(api, import_id, "completed")
        calls_before = len(llm.batches)

        assert api.post(f"/imports/{import_id}/reclassify?ignore_cache=true").status_code == 202
        data = wait_for_status(api, import_id, "completed")

    assert len(llm.batches) == calls_before + 1
    assert data["classification"]["cache_hits"] == 0


def test_llm_fora_passa_pelas_filas_de_retry_e_termina_na_dlq(
    database_url: str, rabbitmq_url: str
) -> None:
    llm = AlwaysDown(answer, version=f"v-{uuid4().hex[:8]}")
    with stack(database_url, rabbitmq_url, llm) as (api, _, queue):
        import_id = api.post("/imports", content=BODY, headers=CSV).json()["id"]
        data = wait_for_status(api, import_id, "failed")

        async def dead_letters() -> int:
            async with await aio_pika.connect(rabbitmq_url) as connection:
                channel = await connection.channel()
                dlq = await channel.declare_queue(f"{queue}.dlq", durable=True, passive=True)
                return dlq.declaration_result.message_count or 0

        in_dlq = asyncio.run(dead_letters())

    # 1 tentativa + 2 retentativas (100 ms e 200 ms, pelas filas com TTL).
    assert len(llm.batches) == 3
    assert "429" in data["classification"]["error_message"]
    assert in_dlq == 1
    assert categories(database_url, import_id)[0][1] is None


def test_sem_chave_o_worker_sobe_e_nao_consome(database_url: str, rabbitmq_url: str) -> None:
    with stack(database_url, rabbitmq_url, None, gemini_api_key=None) as (api, worker, queue):
        health = worker.get("/health").json()
        import_id = api.post("/imports", content=BODY, headers=CSV).json()["id"]
        time.sleep(1)  # tempo de sobra para o relay publicar
        status_ = api.get(f"/imports/{import_id}").json()["classification"]["status"]

        async def waiting() -> int:
            async with await aio_pika.connect(rabbitmq_url) as connection:
                channel = await connection.channel()
                main = await channel.declare_queue(queue, durable=True, passive=True)
                return main.declaration_result.message_count or 0

        in_queue = asyncio.run(waiting())

    assert health == {"status": "degraded", "classification": "disabled", "consuming": False}
    assert status_ == "pending"
    assert in_queue == 1  # esperando o worker subir com a chave
