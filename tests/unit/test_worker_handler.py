import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from uuid import UUID, uuid4

from classificador.classification.model import DescriptionToClassify, RawLabel
from classificador.classification.ports import LlmUnavailableError
from classificador.classification.service import ClassificationService
from classificador.messaging.topology import build_topology
from classificador.worker.handler import (
    RETRY_COUNT_HEADER,
    ClassificationHandler,
    Message,
    Republisher,
)
from classificador.worker.metrics import WorkerMetrics

from .classification_fakes import FakeLlm, InMemoryClassificationRepository

TOPOLOGY = build_topology("classifications", [100, 200])


@dataclass
class FakeMessage:
    body: bytes
    headers: Mapping[str, object] = field(default_factory=dict)
    type: str | None = "import.completed"
    acked: bool = False
    nacked: bool | None = None

    async def ack(self) -> None:
        self.acked = True

    async def nack(self, *, requeue: bool = True) -> None:
        self.nacked = requeue


class FakeRepublisher(Republisher):
    def __init__(self) -> None:
        self.sent: list[tuple[str, dict[str, object]]] = []
        self.fail = False

    async def republish(self, queue: str, message: Message, headers: dict[str, object]) -> None:
        if self.fail:
            raise ConnectionError("broker não confirmou")
        self.sent.append((queue, headers))


def answer(item: DescriptionToClassify) -> RawLabel:
    return RawLabel(0, "transporte", 0.9)


class AlwaysDown(FakeLlm):
    async def classify(self, batch: Sequence[DescriptionToClassify]) -> list[RawLabel]:
        raise LlmUnavailableError("429 cota esgotada")


class BadKey(FakeLlm):
    async def classify(self, batch: Sequence[DescriptionToClassify]) -> list[RawLabel]:
        raise PermissionError("403 chave inválida")


Setup = tuple[
    ClassificationHandler, InMemoryClassificationRepository, FakeRepublisher, WorkerMetrics, UUID
]


def setup(llm: FakeLlm | None = None) -> Setup:
    repo = InMemoryClassificationRepository()
    import_id = uuid4()
    repo.transactions[import_id] = ["uber trip"]
    service = ClassificationService(
        repo, llm or FakeLlm(answer), batch_size=10, max_calls_per_import=10, min_confidence=0.6
    )
    republisher = FakeRepublisher()
    metrics = WorkerMetrics()
    handler = ClassificationHandler(service, repo, republisher, TOPOLOGY, metrics)
    return handler, repo, republisher, metrics, import_id


def message_for(import_id: object, retries: int | None = None) -> FakeMessage:
    headers = {RETRY_COUNT_HEADER: retries} if retries is not None else {}
    return FakeMessage(json.dumps({"import_id": str(import_id)}).encode(), headers)


def metric(metrics: WorkerMetrics, outcome: str) -> float:
    value = metrics.registry.get_sample_value("classifier_messages_total", {"outcome": outcome})
    return value or 0.0


async def test_sucesso_classifica_e_da_ack() -> None:
    handler, repo, republisher, metrics, import_id = setup()
    message = message_for(import_id)

    await handler.handle(message)

    assert message.acked
    assert republisher.sent == []
    assert repo.summaries[import_id].status == "completed"
    assert metric(metrics, "completed") == 1


async def test_falha_transitoria_vai_para_o_proximo_nivel_de_retry() -> None:
    handler, repo, republisher, metrics, import_id = setup(AlwaysDown(answer))

    await handler.handle(message_for(import_id))
    await handler.handle(message_for(import_id, retries=1))

    assert [(queue, headers[RETRY_COUNT_HEADER]) for queue, headers in republisher.sent] == [
        ("classifications.retry.100ms", 1),
        ("classifications.retry.200ms", 2),
    ]
    assert repo.errors[-1][2] is False  # ainda não é final
    assert metric(metrics, "retry") == 2


async def test_tentativas_esgotadas_vao_para_a_dlq_e_marcam_failed() -> None:
    handler, repo, republisher, _, import_id = setup(AlwaysDown(answer))
    message = message_for(import_id, retries=2)

    await handler.handle(message)

    [(queue, headers)] = republisher.sent
    assert queue == "classifications.dlq"
    assert "429" in str(headers["x-dead-letter-reason"])
    assert repo.errors == [(import_id, "LlmUnavailableError: 429 cota esgotada", True)]
    assert message.acked


async def test_falha_inesperada_vai_direto_para_a_dlq() -> None:
    handler, repo, republisher, _, import_id = setup(BadKey(answer))

    await handler.handle(message_for(import_id))

    assert [queue for queue, _ in republisher.sent] == ["classifications.dlq"]
    assert repo.errors[0][2] is True


async def test_payload_invalido_vai_para_a_dlq() -> None:
    handler, _, republisher, metrics, _ = setup()
    message = FakeMessage(b'{"import_id": "nao-e-uuid"}')

    await handler.handle(message)

    [(queue, headers)] = republisher.sent
    assert queue == "classifications.dlq"
    assert "payload inválido" in str(headers["x-dead-letter-reason"])
    assert message.acked
    assert metric(metrics, "invalid") == 1


async def test_importacao_inexistente_e_descartada() -> None:
    handler, _, republisher, metrics, _ = setup()
    message = message_for(uuid4())

    await handler.handle(message)

    assert message.acked
    assert republisher.sent == []
    assert metric(metrics, "not_found") == 1


async def test_se_nem_o_encaminhamento_funciona_devolve_a_fila_sem_ack() -> None:
    handler, _, republisher, _, import_id = setup(AlwaysDown(answer))
    republisher.fail = True
    message = message_for(import_id)

    await handler.handle(message)

    assert not message.acked
    assert message.nacked is True
