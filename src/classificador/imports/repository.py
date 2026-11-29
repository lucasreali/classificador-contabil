from abc import ABC, abstractmethod
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import UUID

from classificador.domain.transactions import RowResult

ClassificationStatus = Literal["pending", "running", "completed", "partial", "failed"]


@dataclass(frozen=True, slots=True)
class ClassificationState:
    status: ClassificationStatus
    distinct_descriptions: int
    cache_hits: int
    llm_calls: int
    classified_rows: int
    needs_review_rows: int
    prompt_version: str | None
    model: str | None
    error_message: str | None
    finished_at: datetime | None


@dataclass(frozen=True, slots=True)
class ImportRecord:
    id: UUID
    original_filename: str | None
    total_rows: int
    valid_rows: int
    invalid_rows: int
    created_at: datetime
    classification: ClassificationState


@dataclass(frozen=True, slots=True)
class StoredError:
    row_number: int
    field: str
    value: str
    reason: str


class ImportRepository(ABC):
    @abstractmethod
    async def save(self, original_filename: str | None, rows: Iterable[RowResult]) -> ImportRecord:
        """Grava a importação inteira numa transação: transações, erros, estado da
        classificação e o evento `import.completed` no outbox. Se `rows` levantar
        (arquivo inutilizável), nada é gravado."""

    @abstractmethod
    async def get(self, import_id: UUID) -> ImportRecord | None: ...

    @abstractmethod
    async def errors(self, import_id: UUID) -> list[StoredError]: ...

    @abstractmethod
    async def request_reclassification(self, import_id: UUID, *, ignore_cache: bool) -> bool:
        """Volta a classificação para `pending`, zera o contador de chamadas e grava o evento
        classification.requested no outbox, numa transação. False se a importação não existe."""
