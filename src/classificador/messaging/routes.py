from classificador.domain.events import CLASSIFICATION_REQUESTED, IMPORT_COMPLETED

ALL_EVENT_TYPES = (IMPORT_COMPLETED, CLASSIFICATION_REQUESTED)


def event_routes(classification_queue: str) -> dict[str, str]:
    """Tipo de evento -> fila de destino. Os dois pedem a mesma coisa: classificar."""
    return {
        IMPORT_COMPLETED: classification_queue,
        CLASSIFICATION_REQUESTED: classification_queue,
    }
