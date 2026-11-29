import logging
import os


def configure_logging() -> None:
    """Logs da aplicação no mesmo formato e destino dos do uvicorn (stderr do container)."""
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
