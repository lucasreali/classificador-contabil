"""Contratos dos eventos. Carregam só referências: o estado vive no banco."""

from uuid import UUID

from pydantic import BaseModel, ConfigDict

# Publicado no fim de um upload, na mesma transação que grava as transações.
IMPORT_COMPLETED = "import.completed"
# Publicado por POST /imports/{id}/reclassify.
CLASSIFICATION_REQUESTED = "classification.requested"


class ClassificationRequest(BaseModel):
    """Payload dos dois eventos acima: os dois pedem a mesma coisa, classificar uma importação."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    import_id: UUID
    # Reclassificação forçada: ignora o cache e pergunta de novo ao LLM.
    ignore_cache: bool = False
