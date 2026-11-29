import time
from collections.abc import Sequence

from prometheus_client import CollectorRegistry, Counter, Histogram

from classificador.classification.model import DescriptionToClassify, RawLabel
from classificador.classification.ports import LlmClassifier, LlmUnavailableError


class WorkerMetrics:
    """Registro próprio (e não o global do prometheus_client): cada app, inclusive nos
    testes, tem seus contadores, sem colisão de nomes."""

    def __init__(self) -> None:
        self.registry = CollectorRegistry()
        self.messages = Counter(
            "classifier_messages_total",
            "Mensagens processadas, por desfecho",
            ["outcome"],
            registry=self.registry,
        )
        self.llm_calls = Counter(
            "classifier_llm_calls_total",
            "Chamadas ao LLM, por resultado",
            ["result"],
            registry=self.registry,
        )
        self.llm_latency = Histogram(
            "classifier_llm_call_seconds",
            "Duração de cada chamada ao LLM (inclui retentativas internas)",
            buckets=(0.5, 1, 2, 5, 10, 20, 40, 80),
            registry=self.registry,
        )
        self.descriptions = Counter(
            "classifier_descriptions_total",
            "Descrições distintas por origem da categoria",
            ["source"],
            registry=self.registry,
        )
        self.rows_needs_review = Counter(
            "classifier_rows_needs_review_total",
            "Transações marcadas para revisão humana",
            registry=self.registry,
        )


class InstrumentedLlm(LlmClassifier):
    """Decorador: conta e cronometra cada chamada ao LLM real, sem o serviço saber."""

    def __init__(self, inner: LlmClassifier, metrics: WorkerMetrics) -> None:
        self._inner = inner
        self._metrics = metrics

    @property
    def model(self) -> str:
        return self._inner.model

    @property
    def prompt_version(self) -> str:
        return self._inner.prompt_version

    async def classify(self, batch: Sequence[DescriptionToClassify]) -> list[RawLabel]:
        started = time.monotonic()
        try:
            labels = await self._inner.classify(batch)
        except LlmUnavailableError:
            self._metrics.llm_calls.labels("unavailable").inc()
            raise
        except Exception:
            self._metrics.llm_calls.labels("error").inc()
            raise
        finally:
            self._metrics.llm_latency.observe(time.monotonic() - started)
        self._metrics.llm_calls.labels("ok").inc()
        return labels
