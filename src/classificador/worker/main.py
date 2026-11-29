import os

import uvicorn
from fastapi import FastAPI

from classificador.config import Settings
from classificador.logging_setup import configure_logging
from classificador.worker.app import create_worker_app


def app_factory() -> FastAPI:
    configure_logging()
    return create_worker_app(Settings())


def main() -> None:
    uvicorn.run(
        "classificador.worker.main:app_factory",
        factory=True,
        # Dentro do container, escutar em todas as interfaces é o que o publish do compose exige.
        host=os.environ.get("HOST", "0.0.0.0"),  # noqa: S104
        port=int(os.environ.get("PORT", "8001")),
    )
