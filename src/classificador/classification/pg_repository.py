import logging
from collections.abc import Sequence
from uuid import UUID

from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from classificador.classification.model import (
    Classification,
    DescriptionToClassify,
    Direction,
)
from classificador.classification.ports import (
    AppliedCounts,
    Claim,
    ClassificationRepository,
    PendingWork,
    RunSummary,
)

logger = logging.getLogger(__name__)

# O DISTINCT e o sinal predominante são calculados no banco: para uma importação de
# milhões de linhas, o Python recebe só as descrições distintas que faltam no cache.
_PENDING_SQL = """
WITH distinct_descriptions AS (
    SELECT normalize_description(description)          AS normalized,
           min(description)                            AS sample,
           count(*) FILTER (WHERE amount_cents < 0)    AS debits,
           count(*) FILTER (WHERE amount_cents >= 0)   AS credits
      FROM transactions
     WHERE import_id = %(import_id)s
     GROUP BY 1
)
SELECT d.normalized, d.sample, d.debits, d.credits,
       (SELECT count(*) FROM distinct_descriptions) AS total
  FROM distinct_descriptions d
  JOIN import_classifications ic ON ic.import_id = %(import_id)s
  LEFT JOIN description_classifications c ON c.normalized_description = d.normalized
 WHERE c.normalized_description IS NULL
    OR c.prompt_version <> %(prompt_version)s
    OR (%(ignore_cache)s AND c.classified_at < ic.requested_at)
 ORDER BY d.normalized
"""

_UPSERT_SQL = """
INSERT INTO description_classifications
    (normalized_description, category, confidence, needs_review, prompt_version, model)
VALUES (%s, %s, %s, %s, %s, %s)
ON CONFLICT (normalized_description) DO UPDATE
   SET category       = EXCLUDED.category,
       confidence     = EXCLUDED.confidence,
       needs_review   = EXCLUDED.needs_review,
       prompt_version = EXCLUDED.prompt_version,
       model          = EXCLUDED.model,
       classified_at  = now()
"""

# Uma faixa de ids por vez, cada uma na sua transação: nenhum lock longo sobre a tabela e
# nenhuma linha trazida ao Python. O IS DISTINCT FROM evita reescrever linhas que já têm a
# categoria certa: no Postgres todo UPDATE cria uma versão nova da linha (MVCC), então
# reaplicar sem esse filtro geraria bloat à toa.
_APPLY_SQL = """
UPDATE transactions t
   SET category = c.category,
       needs_review = c.needs_review
  FROM description_classifications c
 WHERE t.import_id = %(import_id)s
   AND t.id >= %(from_id)s AND t.id < %(to_id)s
   AND c.normalized_description = normalize_description(t.description)
   AND (t.category IS DISTINCT FROM c.category OR t.needs_review <> c.needs_review)
"""


class PgClassificationRepository(ClassificationRepository):
    def __init__(self, pool: AsyncConnectionPool[AsyncConnection], apply_batch_rows: int) -> None:
        self._pool = pool
        self._apply_batch_rows = apply_batch_rows

    async def claim(self, import_id: UUID) -> Claim | None:
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                "UPDATE import_classifications"
                "   SET status = 'running', attempts = attempts + 1, started_at = now(),"
                "       finished_at = NULL"
                " WHERE import_id = %s RETURNING llm_calls",
                (import_id,),
            )
            row = await cur.fetchone()
        return Claim(llm_calls_so_far=row[0]) if row else None

    async def pending(
        self, import_id: UUID, prompt_version: str, ignore_cache: bool
    ) -> PendingWork:
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                _PENDING_SQL,
                {
                    "import_id": import_id,
                    "prompt_version": prompt_version,
                    "ignore_cache": ignore_cache,
                },
            )
            rows = await cur.fetchall()
            if rows:
                total = int(rows[0][4])
            else:
                count = await conn.execute(
                    "SELECT count(DISTINCT normalize_description(description))"
                    " FROM transactions WHERE import_id = %s",
                    (import_id,),
                )
                total = int((await count.fetchone() or (0,))[0])
        to_classify = [
            DescriptionToClassify(normalized, sample, _direction(debits, credits))
            for normalized, sample, debits, credits, _ in rows
        ]
        return PendingWork(total, total - len(to_classify), to_classify)

    async def save(
        self,
        import_id: UUID,
        results: Sequence[Classification],
        *,
        prompt_version: str,
        model: str,
        from_llm_call: bool,
    ) -> None:
        async with self._pool.connection() as conn, conn.transaction():
            async with conn.cursor() as cur:
                await cur.executemany(
                    _UPSERT_SQL,
                    [
                        (
                            r.normalized,
                            r.category.value,
                            r.confidence,
                            r.needs_review,
                            prompt_version,
                            model,
                        )
                        for r in results
                    ],
                )
            if from_llm_call:
                await conn.execute(
                    "UPDATE import_classifications"
                    "   SET llm_calls = llm_calls + 1, prompt_version = %s, model = %s"
                    " WHERE import_id = %s",
                    (prompt_version, model, import_id),
                )

    async def apply(self, import_id: UUID) -> AppliedCounts:
        async with self._pool.connection() as conn:
            await conn.set_autocommit(True)
            cur = await conn.execute(
                "SELECT min(id), max(id) FROM transactions WHERE import_id = %s", (import_id,)
            )
            first, last = await cur.fetchone() or (None, None)
            updated = 0
            if first is not None and last is not None:
                for from_id in range(first, last + 1, self._apply_batch_rows):
                    result = await conn.execute(
                        _APPLY_SQL,
                        {
                            "import_id": import_id,
                            "from_id": from_id,
                            "to_id": from_id + self._apply_batch_rows,
                        },
                    )
                    updated += result.rowcount
            logger.info("importação %s: %d transações atualizadas", import_id, updated)
            cur = await conn.execute(
                "SELECT count(category), count(*) FILTER (WHERE needs_review)"
                " FROM transactions WHERE import_id = %s",
                (import_id,),
            )
            classified, needs_review = await cur.fetchone() or (0, 0)
        return AppliedCounts(int(classified), int(needs_review))

    async def finish(self, import_id: UUID, summary: RunSummary) -> None:
        async with self._pool.connection() as conn:
            await conn.execute(
                "UPDATE import_classifications"
                "   SET status = %s, distinct_descriptions = %s, cache_hits = %s,"
                "       llm_calls = %s, classified_rows = %s, needs_review_rows = %s,"
                "       prompt_version = %s, model = %s, error_message = NULL,"
                "       finished_at = now()"
                " WHERE import_id = %s",
                (
                    summary.status,
                    summary.distinct_descriptions,
                    summary.cache_hits,
                    summary.llm_calls,
                    summary.classified_rows,
                    summary.needs_review_rows,
                    summary.prompt_version,
                    summary.model,
                    import_id,
                ),
            )

    async def record_error(self, import_id: UUID, message: str, *, final: bool) -> None:
        async with self._pool.connection() as conn:
            await conn.execute(
                "UPDATE import_classifications"
                "   SET error_message = %s,"
                "       status = CASE WHEN %s THEN 'failed'::classification_status"
                "                     ELSE status END,"
                "       finished_at = CASE WHEN %s THEN now() ELSE finished_at END"
                " WHERE import_id = %s",
                (message[:1_000], final, final, import_id),
            )


def _direction(debits: int, credits: int) -> Direction:
    if debits and not credits:
        return "debito"
    if credits and not debits:
        return "credito"
    return "misto"
