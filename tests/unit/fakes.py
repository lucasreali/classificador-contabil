from collections.abc import Iterable
from datetime import UTC, datetime
from uuid import UUID, uuid4

from classificador.domain.transactions import InvalidRow, RowResult
from classificador.imports.repository import (
    ClassificationState,
    ImportRecord,
    ImportRepository,
    StoredError,
)


class InMemoryImportRepository(ImportRepository):
    """Mesma semântica do Postgres: se `rows` levantar no meio, nada fica gravado."""

    def __init__(self) -> None:
        self.records: dict[UUID, ImportRecord] = {}
        self.stored_errors: dict[UUID, list[StoredError]] = {}
        self.reclassifications: list[tuple[UUID, bool]] = []

    async def save(self, original_filename: str | None, rows: Iterable[RowResult]) -> ImportRecord:
        materialized = list(rows)
        invalid = [row for row in materialized if isinstance(row, InvalidRow)]
        record = ImportRecord(
            id=uuid4(),
            original_filename=original_filename,
            total_rows=len(materialized),
            valid_rows=len(materialized) - len(invalid),
            invalid_rows=len(invalid),
            created_at=datetime.now(UTC),
            classification=ClassificationState(
                status="pending",
                distinct_descriptions=0,
                cache_hits=0,
                llm_calls=0,
                classified_rows=0,
                needs_review_rows=0,
                prompt_version=None,
                model=None,
                error_message=None,
                finished_at=None,
            ),
        )
        self.records[record.id] = record
        self.stored_errors[record.id] = [
            StoredError(row.row_number, error.field, error.value, error.reason)
            for row in invalid
            for error in row.errors
        ]
        return record

    async def get(self, import_id: UUID) -> ImportRecord | None:
        return self.records.get(import_id)

    async def errors(self, import_id: UUID) -> list[StoredError]:
        return self.stored_errors.get(import_id, [])

    async def request_reclassification(self, import_id: UUID, *, ignore_cache: bool) -> bool:
        record = self.records.get(import_id)
        if record is None:
            return False
        self.reclassifications.append((import_id, ignore_cache))
        return True
