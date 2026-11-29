import io
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from tempfile import SpooledTemporaryFile
from typing import Annotated
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response, status
from fastapi.responses import JSONResponse
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from classificador.api.schemas import ErrorOut, ImportErrorsOut, ImportOut
from classificador.config import Settings
from classificador.imports.csv_reader import CsvFormatError, read_rows
from classificador.imports.pg_repository import PgImportRepository
from classificador.imports.repository import ImportRepository
from classificador.messaging.publisher import RabbitEventPublisher
from classificador.messaging.routes import event_routes
from classificador.messaging.topology import build_topology
from classificador.outbox.relay import OutboxRelay
from classificador.outbox.store import PgOutboxStore

# Até aqui o upload fica em memória; acima disso o SpooledTemporaryFile passa para o disco.
_SPOOL_MEMORY_BYTES = 8 * 1024 * 1024
_CSV_CONTENT_TYPES = {"text/csv", "application/csv"}


def create_app(settings: Settings, *, repository: ImportRepository | None = None) -> FastAPI:
    """`repository` substitui o Postgres nos testes unitários."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if repository is not None:
            app.state.pool = None
            app.state.repository = repository
            app.state.relay = None
            yield
            return
        pool: AsyncConnectionPool[AsyncConnection] = AsyncConnectionPool(
            str(settings.database_url), min_size=1, max_size=10, open=False
        )
        await pool.open()
        app.state.pool = pool
        app.state.repository = PgImportRepository(pool, settings.max_stored_errors)
        publisher = RabbitEventPublisher(
            settings.rabbitmq_url,
            event_routes(settings.classification_queue),
            build_topology(settings.classification_queue, settings.retry_delays_ms),
            timeout_s=settings.publish_timeout_s,
        )
        relay = OutboxRelay(
            PgOutboxStore(pool),
            publisher,
            poll_interval_s=settings.outbox_poll_interval_s,
            batch_size=settings.outbox_batch_size,
        )
        app.state.relay = relay
        relay.start()
        try:
            yield
        finally:
            await relay.stop()
            await publisher.close()
            await pool.close()

    app = FastAPI(title="Classificador contábil", lifespan=lifespan)

    def get_repository(request: Request) -> ImportRepository:
        repo: ImportRepository = request.app.state.repository
        return repo

    Repo = Annotated[ImportRepository, Depends(get_repository)]

    @app.get("/health")
    async def health(request: Request) -> JSONResponse:
        pool: AsyncConnectionPool[AsyncConnection] | None = request.app.state.pool
        if pool is not None:
            try:
                async with pool.connection(timeout=2) as conn:
                    await conn.execute("SELECT 1")
            except Exception as error:
                return JSONResponse(
                    {"status": "unavailable", "database": str(error)},
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                )
        return JSONResponse({"status": "ok"})

    @app.post("/imports", status_code=status.HTTP_201_CREATED)
    async def upload(
        request: Request,
        response: Response,
        repo: Repo,
        filename: Annotated[str | None, Query(max_length=255)] = None,
    ) -> ImportOut:
        """Recebe o CSV como corpo bruto (`text/csv`), sem multipart:
        `curl --data-binary @extrato.csv -H 'Content-Type: text/csv' .../imports`."""
        content_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
        if content_type not in _CSV_CONTENT_TYPES:
            raise HTTPException(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, "envie text/csv")

        with SpooledTemporaryFile(max_size=_SPOOL_MEMORY_BYTES) as spool:
            size = 0
            async for chunk in request.stream():
                size += len(chunk)
                if size > settings.max_upload_bytes:
                    raise HTTPException(
                        status.HTTP_413_CONTENT_TOO_LARGE,
                        f"arquivo acima de {settings.max_upload_bytes} bytes",
                    )
                spool.write(chunk)
            if size == 0:
                raise HTTPException(status.HTTP_400_BAD_REQUEST, "arquivo vazio")
            spool.seek(0)
            # utf-8-sig descarta o BOM que planilhas costumam gravar no início.
            with io.TextIOWrapper(spool, encoding="utf-8-sig", newline="") as text:
                try:
                    record = await repo.save(filename, read_rows(text))
                except CsvFormatError as error:
                    raise HTTPException(
                        status.HTTP_422_UNPROCESSABLE_CONTENT, str(error)
                    ) from error

        # O evento já está commitado no outbox; o aviso só antecipa o polling do relay.
        relay: OutboxRelay | None = request.app.state.relay
        if relay is not None:
            relay.notify()
        response.headers["Location"] = f"/imports/{record.id}"
        return ImportOut.from_record(record)

    @app.get("/imports/{import_id}")
    async def get_import(import_id: UUID, repo: Repo) -> ImportOut:
        record = await repo.get(import_id)
        if record is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "importação não encontrada")
        return ImportOut.from_record(record)

    @app.get("/imports/{import_id}/errors")
    async def get_errors(import_id: UUID, repo: Repo) -> ImportErrorsOut:
        record = await repo.get(import_id)
        if record is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "importação não encontrada")
        errors = await repo.errors(import_id)
        return ImportErrorsOut(
            invalid_rows=record.invalid_rows,
            items=[ErrorOut.from_stored(error) for error in errors],
        )

    @app.post("/imports/{import_id}/reclassify", status_code=status.HTTP_202_ACCEPTED)
    async def reclassify(
        import_id: UUID,
        request: Request,
        repo: Repo,
        ignore_cache: bool = False,
    ) -> ImportOut:
        """Pede uma nova classificação. `ignore_cache=true` pergunta de novo ao LLM mesmo o
        que já está no cache (ex.: depois de corrigir o prompt ou trocar de modelo)."""
        if not await repo.request_reclassification(import_id, ignore_cache=ignore_cache):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "importação não encontrada")
        relay: OutboxRelay | None = request.app.state.relay
        if relay is not None:
            relay.notify()
        record = await repo.get(import_id)
        if record is None:  # apagada entre as duas consultas
            raise HTTPException(status.HTTP_404_NOT_FOUND, "importação não encontrada")
        return ImportOut.from_record(record)

    return app
