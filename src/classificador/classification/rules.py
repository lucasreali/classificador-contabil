"""O que vale da resposta do modelo. A regra é nunca inventar categoria: o que não for
válido e confiável vira "outros" e fica marcado para revisão humana."""

import math
from collections.abc import Sequence

from classificador.classification.model import Classification, DescriptionToClassify, RawLabel
from classificador.domain.categories import AccountingCategory


def resolve(
    batch: Sequence[DescriptionToClassify],
    labels: Sequence[RawLabel],
    min_confidence: float,
) -> list[Classification]:
    """Uma classificação por item do lote, na ordem do lote, aconteça o que acontecer:
    - item que o modelo não devolveu: outros, revisão;
    - índice fora do lote ou repetido: descartado (vale a primeira ocorrência);
    - categoria fora do enum ou confiança fora de [0, 1]: outros, revisão;
    - confiança abaixo de `min_confidence`: outros, revisão (a confiança é mantida, para
      quem revisa saber o quanto o modelo hesitou).
    """
    by_index: dict[int, RawLabel] = {}
    for label in labels:
        if 0 <= label.index < len(batch) and label.index not in by_index:
            by_index[label.index] = label

    return [_decide(item, by_index.get(index), min_confidence) for index, item in enumerate(batch)]


def fallback(item: DescriptionToClassify) -> Classification:
    return Classification(item.normalized, AccountingCategory.OUTROS, 0.0, needs_review=True)


def _decide(
    item: DescriptionToClassify, label: RawLabel | None, min_confidence: float
) -> Classification:
    if label is None or not _is_valid_confidence(label.confidence):
        return fallback(item)
    try:
        category = AccountingCategory(label.category)
    except ValueError:
        return fallback(item)
    confidence = round(label.confidence, 2)
    if confidence < min_confidence:
        return Classification(item.normalized, AccountingCategory.OUTROS, confidence, True)
    # "outros" com confiança alta é uma resposta legítima, mas ainda assim vale revisão:
    # é a categoria que não diz nada sobre o lançamento.
    needs_review = category is AccountingCategory.OUTROS
    return Classification(item.normalized, category, confidence, needs_review)


def _is_valid_confidence(value: float) -> bool:
    return isinstance(value, int | float) and math.isfinite(value) and 0.0 <= value <= 1.0
