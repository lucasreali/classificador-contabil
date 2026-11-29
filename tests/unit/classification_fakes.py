from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from uuid import UUID

from classificador.classification.model import Classification, DescriptionToClassify, RawLabel
from classificador.classification.ports import (
    AppliedCounts,
    Claim,
    ClassificationRepository,
    LlmClassifier,
    LlmUnavailableError,
    PendingWork,
    RunSummary,
)

Answer = Callable[[DescriptionToClassify], RawLabel | None]


class FakeLlm(LlmClassifier):
    """Responde por uma função (descrição -> rótulo). Registra os lotes recebidos e pode
    falhar como o provedor real, numa chamada específica."""

    def __init__(self, answer: Answer, *, version: str = "v1") -> None:
        self._answer = answer
        self._version = version
        self.batches: list[list[str]] = []
        self.fail_on_call: int | None = None

    @property
    def model(self) -> str:
        return "fake-llm"

    @property
    def prompt_version(self) -> str:
        return self._version

    async def classify(self, batch: Sequence[DescriptionToClassify]) -> list[RawLabel]:
        if len(self.batches) + 1 == self.fail_on_call:
            self.fail_on_call = None
            raise LlmUnavailableError("429 cota esgotada")
        self.batches.append([item.normalized for item in batch])
        labels = []
        for index, item in enumerate(batch):
            label = self._answer(item)
            if label is not None:
                labels.append(RawLabel(index, label.category, label.confidence))
        return labels


@dataclass
class CacheEntry:
    result: Classification
    prompt_version: str
    # Ordem de gravação: simula classified_at, para o ignore_cache.
    sequence: int


@dataclass
class InMemoryClassificationRepository(ClassificationRepository):
    """Transações representadas só pela descrição já normalizada."""

    transactions: dict[UUID, list[str]] = field(default_factory=dict)
    cache: dict[str, CacheEntry] = field(default_factory=dict)
    llm_calls: dict[UUID, int] = field(default_factory=dict)
    # Momento (na mesma escala de `sequence`) do último pedido de reclassificação.
    requested_at: dict[UUID, int] = field(default_factory=dict)
    summaries: dict[UUID, RunSummary] = field(default_factory=dict)
    errors: list[tuple[UUID, str, bool]] = field(default_factory=list)
    _clock: int = 0

    async def claim(self, import_id: UUID) -> Claim | None:
        if import_id not in self.transactions:
            return None
        return Claim(self.llm_calls.get(import_id, 0))

    async def pending(
        self, import_id: UUID, prompt_version: str, ignore_cache: bool
    ) -> PendingWork:
        distinct = sorted(set(self.transactions[import_id]))
        cutoff = self.requested_at.get(import_id, -1) if ignore_cache else -1

        def fresh(normalized: str) -> bool:
            entry = self.cache.get(normalized)
            return (
                entry is not None
                and entry.prompt_version == prompt_version
                and entry.sequence > cutoff
            )

        missing = [d for d in distinct if not fresh(d)]
        return PendingWork(
            distinct_descriptions=len(distinct),
            cache_hits=len(distinct) - len(missing),
            to_classify=[DescriptionToClassify(d, d.upper(), "debito") for d in missing],
        )

    async def save(
        self,
        import_id: UUID,
        results: Sequence[Classification],
        *,
        prompt_version: str,
        model: str,
        from_llm_call: bool,
    ) -> None:
        for result in results:
            self._clock += 1
            self.cache[result.normalized] = CacheEntry(result, prompt_version, self._clock)
        if from_llm_call:
            self.llm_calls[import_id] = self.llm_calls.get(import_id, 0) + 1

    async def apply(self, import_id: UUID) -> AppliedCounts:
        applied = [self.cache[d].result for d in self.transactions[import_id] if d in self.cache]
        return AppliedCounts(len(applied), sum(r.needs_review for r in applied))

    async def finish(self, import_id: UUID, summary: RunSummary) -> None:
        self.summaries[import_id] = summary

    async def record_error(self, import_id: UUID, message: str, *, final: bool) -> None:
        self.errors.append((import_id, message, final))

    def request_reclassification(self, import_id: UUID) -> None:
        self.requested_at[import_id] = self._clock
        self.llm_calls[import_id] = 0
