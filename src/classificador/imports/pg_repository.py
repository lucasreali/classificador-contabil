import asyncio
from collections.abc import Iterable
from uuid import UUID, uuid4

from psycopg import AsyncConnection
from psycopg.rows import class_row, dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from classificador.domain.events import (
    CLASSIFICATION_REQUESTED,
    IMPORT_COMPLETED,
    ClassificationRequest,
)
from classificador.domain.transactions import InvalidRow, RowResult
from classificador.imports.repository import (
    ClassificationState,
    ImportRecord,
    ImportRepository,
    StoredError,
)

# A leitura e a validação são síncronas; a cada N linhas o laço devolve o controle ao
# event loop, para um upload grande não travar health checks e outras requisições.
_YIELD_EVERY_ROWS = 1_000

_SELECT_IMPORT = """
    SELECT i.id, i.original_filename, i.total_rows, i.valid_rows, i.invalid_rows, i.created_at,
           c.status, c.distinct_descriptions, c.cache_hits, c.llm_calls, c.classified_rows,
           c.needs_review_rows, c.prompt_version, c.model, c.error_message, c.finished_at
      FROM imports i
      JOIN import_classifications c ON c.import_id = i.id
     WHERE i.id = %s
"""


class PgImportRepository(ImportRepository):
    def __init__(self, pool: AsyncConnectionPool[AsyncConnection], max_stored_errors: int) -> None:
        self._pool = pool
        self._max_stored_errors = max_stored_errors

    async def save(self, original_filename: str | None, rows: Iterable[RowResult]) -> ImportRecord:
        import_id = uuid4()
        async with self._pool.connection() as conn, conn.transaction():
            # A importação entra primeiro (as transações têm FK para ela) e recebe os
            # contadores no fim, ainda na mesma transação.
            await conn.execute(
                "INSERT INTO imports (id, original_filename, total_rows, valid_rows, invalid_rows)"
                " VALUES (%s, %s, 0, 0, 0)",
                (import_id, original_filename),
            )
            total = valid = 0
            errors: list[tuple[UUID, int, str, str, str]] = []
            async with conn.cursor().copy(
                "COPY transactions"
                " (import_id, row_number, external_id, occurred_on, description, amount_cents)"
                " FROM STDIN"
            ) as copy:
                for row in rows:
                    total += 1
                    if isinstance(row, InvalidRow):
                        # Conta todas, guarda só as primeiras: um arquivo de 1M de linhas
                        # inválidas não vira 1M de registros de erro.
                        for error in row.errors:
                            if len(errors) < self._max_stored_errors:
                                errors.append(
                                    (
                                        import_id,
                                        row.row_number,
                                        error.field,
                                        error.value,
                                        error.reason,
                                    )
                                )
                    else:
                        valid += 1
                        await copy.write_row(
                            (
                                import_id,
                                row.row_number,
                                row.external_id,
                                row.occurred_on,
                                row.description,
                                row.amount_cents,
                            )
                        )
                    if total % _YIELD_EVERY_ROWS == 0:
                        await asyncio.sleep(0)

            if errors:
                async with conn.cursor() as cur:
                    await cur.executemany(
                        "INSERT INTO import_errors (import_id, row_number, field, value, reason)"
                        " VALUES (%s, %s, %s, %s, %s)",
                        errors,
                    )
            await conn.execute(
                "UPDATE imports SET total_rows = %s, valid_rows = %s, invalid_rows = %s"
                " WHERE id = %s",
                (total, valid, total - valid, import_id),
            )
            await conn.execute(
                "INSERT INTO import_classifications (import_id) VALUES (%s)", (import_id,)
            )
            event = ClassificationRequest(import_id=import_id)
            await conn.execute(
                "INSERT INTO outbox_events (event_type, payload) VALUES (%s, %s)",
                (IMPORT_COMPLETED, Jsonb(event.model_dump(mode="json"))),
            )
            record = await _fetch_import(conn, import_id)
        if record is None:
            raise RuntimeError(f"importação {import_id} sumiu na própria transação")
        return record

    async def get(self, import_id: UUID) -> ImportRecord | None:
        async with self._pool.connection() as conn:
            return await _fetch_import(conn, import_id)

    async def errors(self, import_id: UUID) -> list[StoredError]:
        async with self._pool.connection() as conn:
            cur = conn.cursor(row_factory=class_row(StoredError))
            await cur.execute(
                "SELECT row_number, field, value, reason FROM import_errors"
                " WHERE import_id = %s ORDER BY id",
                (import_id,),
            )
            return await cur.fetchall()

    async def request_reclassification(self, import_id: UUID, *, ignore_cache: bool) -> bool:
        async with self._pool.connection() as conn, conn.transaction():
            cur = await conn.execute(
                "UPDATE import_classifications"
                "   SET status = 'pending', requested_at = now(), llm_calls = 0, attempts = 0,"
                "       error_message = NULL, started_at = NULL, finished_at = NULL"
                " WHERE import_id = %s",
                (import_id,),
            )
            if cur.rowcount == 0:
                return False
            event = ClassificationRequest(import_id=import_id, ignore_cache=ignore_cache)
            await conn.execute(
                "INSERT INTO outbox_events (event_type, payload) VALUES (%s, %s)",
                (CLASSIFICATION_REQUESTED, Jsonb(event.model_dump(mode="json"))),
            )
        return True


async def _fetch_import(conn: AsyncConnection, import_id: UUID) -> ImportRecord | None:
    cur = conn.cursor(row_factory=dict_row)
    await cur.execute(_SELECT_IMPORT, (import_id,))
    row = await cur.fetchone()
    if row is None:
        return None
    return ImportRecord(
        id=row["id"],
        original_filename=row["original_filename"],
        total_rows=row["total_rows"],
        valid_rows=row["valid_rows"],
        invalid_rows=row["invalid_rows"],
        created_at=row["created_at"],
        classification=ClassificationState(
            status=row["status"],
            distinct_descriptions=row["distinct_descriptions"],
            cache_hits=row["cache_hits"],
            llm_calls=row["llm_calls"],
            classified_rows=row["classified_rows"],
            needs_review_rows=row["needs_review_rows"],
            prompt_version=row["prompt_version"],
            model=row["model"],
            error_message=row["error_message"],
            finished_at=row["finished_at"],
        ),
    )
