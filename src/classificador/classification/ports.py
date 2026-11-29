from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from classificador.classification.model import Classification, DescriptionToClassify, RawLabel
from classificador.imports.repository import ClassificationStatus


class LlmUnavailableError(Exception):
    """Falha transitória do provedor (cota, 5xx, rede) depois das retentativas internas.
    Vale tentar de novo mais tarde: o consumer manda a mensagem para a fila de retry."""


class LlmClassifier(ABC):
    @property
    @abstractmethod
    def model(self) -> str: ...

    @property
    @abstractmethod
    def prompt_version(self) -> str:
        """Muda quando o prompt muda: o que estava no cache com outra versão é refeito."""

    @abstractmethod
    async def classify(self, batch: Sequence[DescriptionToClassify]) -> list[RawLabel]:
        """Uma chamada ao modelo para o lote inteiro. Resposta malformada não é exceção:
        devolve o que der para aproveitar (ou nada), e as regras completam com "outros".
        Levanta LlmUnavailableError quando nem houve resposta."""


@dataclass(frozen=True, slots=True)
class Claim:
    # Chamadas já gastas neste pedido (por tentativas anteriores): contam para o teto.
    llm_calls_so_far: int


@dataclass(frozen=True, slots=True)
class PendingWork:
    distinct_descriptions: int
    cache_hits: int
    to_classify: list[DescriptionToClassify]


@dataclass(frozen=True, slots=True)
class AppliedCounts:
    classified_rows: int
    needs_review_rows: int


@dataclass(frozen=True, slots=True)
class RunSummary:
    status: ClassificationStatus
    distinct_descriptions: int
    cache_hits: int
    llm_calls: int
    classified_rows: int
    needs_review_rows: int
    prompt_version: str
    model: str


class ClassificationRepository(ABC):
    @abstractmethod
    async def claim(self, import_id: UUID) -> Claim | None:
        """Marca a classificação como `running`. None se a importação não existe."""

    @abstractmethod
    async def pending(
        self, import_id: UUID, prompt_version: str, ignore_cache: bool
    ) -> PendingWork:
        """Descrições distintas da importação (o DISTINCT roda no banco) que não têm
        classificação válida no cache. Com `ignore_cache`, vale só o que foi classificado
        depois do pedido de reclassificação."""

    @abstractmethod
    async def save(
        self,
        import_id: UUID,
        results: Sequence[Classification],
        *,
        prompt_version: str,
        model: str,
        from_llm_call: bool,
    ) -> None:
        """Grava no cache e, se veio de uma chamada ao LLM, soma 1 ao contador da
        importação, na mesma transação: uma retentativa sabe quanto já foi gasto."""

    @abstractmethod
    async def apply(self, import_id: UUID) -> AppliedCounts:
        """Copia as categorias do cache para as transações, em lotes, sem trazer as linhas
        para o Python."""

    @abstractmethod
    async def finish(self, import_id: UUID, summary: RunSummary) -> None: ...

    @abstractmethod
    async def record_error(self, import_id: UUID, message: str, *, final: bool) -> None:
        """`final`: sem mais tentativas, o status vira `failed`."""
