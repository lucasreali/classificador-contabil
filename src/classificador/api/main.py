import os

import uvicorn
from fastapi import FastAPI

from classificador.api.app import create_app
from classificador.config import Settings
from classificador.logging_setup import configure_logging


def app_factory() -> FastAPI:
    configure_logging()
    return create_app(Settings())  # lê o ambiente na subida do processo


def main() -> None:
    uvicorn.run(
        "classificador.api.main:app_factory",
        factory=True,
        # Dentro do container, escutar em todas as interfaces é o que o publish do compose exige.
        host=os.environ.get("HOST", "0.0.0.0"),  # noqa: S104
        port=int(os.environ.get("PORT", "8000")),
    )
