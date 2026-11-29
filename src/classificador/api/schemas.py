from datetime import datetime
from uuid import UUID

from pydantic import BaseModel

from classificador.imports.repository import ClassificationStatus, ImportRecord, StoredError


class ClassificationOut(BaseModel):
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


class ImportOut(BaseModel):
    id: UUID
    original_filename: str | None
    total_rows: int
    valid_rows: int
    invalid_rows: int
    created_at: datetime
    classification: ClassificationOut

    @classmethod
    def from_record(cls, record: ImportRecord) -> "ImportOut":
        c = record.classification
        return cls(
            id=record.id,
            original_filename=record.original_filename,
            total_rows=record.total_rows,
            valid_rows=record.valid_rows,
            invalid_rows=record.invalid_rows,
            created_at=record.created_at,
            classification=ClassificationOut(
                status=c.status,
                distinct_descriptions=c.distinct_descriptions,
                cache_hits=c.cache_hits,
                llm_calls=c.llm_calls,
                classified_rows=c.classified_rows,
                needs_review_rows=c.needs_review_rows,
                prompt_version=c.prompt_version,
                model=c.model,
                error_message=c.error_message,
                finished_at=c.finished_at,
            ),
        )


class ErrorOut(BaseModel):
    row_number: int
    field: str
    value: str
    reason: str

    @classmethod
    def from_stored(cls, error: StoredError) -> "ErrorOut":
        return cls(
            row_number=error.row_number, field=error.field, value=error.value, reason=error.reason
        )


class ImportErrorsOut(BaseModel):
    invalid_rows: int
    # Só as primeiras são guardadas (MAX_STORED_ERRORS); `invalid_rows` é a contagem exata.
    items: list[ErrorOut]
