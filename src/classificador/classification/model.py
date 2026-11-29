from dataclasses import dataclass
from typing import Literal

from classificador.domain.categories import AccountingCategory

Direction = Literal["debito", "credito", "misto"]


@dataclass(frozen=True, slots=True)
class DescriptionToClassify:
    """Uma descrição distinta da importação. `normalized` é a chave do cache; `sample` é um
    exemplo original (com maiúsculas e pontuação), que dá mais contexto ao modelo."""

    normalized: str
    sample: str
    # Sinal predominante dos valores: "PIX RECEBIDO" e "PIX ENVIADO" não são a mesma coisa.
    direction: Direction


@dataclass(frozen=True, slots=True)
class RawLabel:
    """Item como o modelo devolveu, antes das regras. `category` ainda é texto livre."""

    index: int
    category: str
    confidence: float


@dataclass(frozen=True, slots=True)
class Classification:
    normalized: str
    category: AccountingCategory
    confidence: float
    needs_review: bool
