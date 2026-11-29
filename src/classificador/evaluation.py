"""Métricas da avaliação contra o conjunto rotulado à mão (eval/rotulados.csv)."""

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass

from classificador.domain.categories import AccountingCategory


@dataclass(frozen=True, slots=True)
class Prediction:
    description: str
    expected: AccountingCategory
    predicted: AccountingCategory
    confidence: float
    needs_review: bool

    @property
    def correct(self) -> bool:
        return self.predicted is self.expected


@dataclass(frozen=True, slots=True)
class CategoryScore:
    category: AccountingCategory
    support: int
    correct: int

    @property
    def accuracy(self) -> float:
        return self.correct / self.support if self.support else 0.0


@dataclass(frozen=True, slots=True)
class Report:
    total: int
    correct: int
    # Fora da revisão: o que o sistema aplicaria sem ninguém olhar.
    auto_accepted: int
    auto_accepted_correct: int
    per_category: list[CategoryScore]
    # confusion[esperada][prevista] = quantidade
    confusion: dict[AccountingCategory, Counter[AccountingCategory]]
    errors: list[Prediction]

    @property
    def accuracy(self) -> float:
        return self.correct / self.total if self.total else 0.0

    @property
    def review_rate(self) -> float:
        return 1 - self.auto_accepted / self.total if self.total else 0.0

    @property
    def auto_accepted_accuracy(self) -> float:
        return self.auto_accepted_correct / self.auto_accepted if self.auto_accepted else 0.0


def evaluate(predictions: Sequence[Prediction]) -> Report:
    confusion: dict[AccountingCategory, Counter[AccountingCategory]] = {
        category: Counter() for category in AccountingCategory
    }
    for p in predictions:
        confusion[p.expected][p.predicted] += 1
    auto = [p for p in predictions if not p.needs_review]
    return Report(
        total=len(predictions),
        correct=sum(p.correct for p in predictions),
        auto_accepted=len(auto),
        auto_accepted_correct=sum(p.correct for p in auto),
        per_category=[
            CategoryScore(
                category, sum(confusion[category].values()), confusion[category][category]
            )
            for category in AccountingCategory
        ],
        confusion=confusion,
        errors=[p for p in predictions if not p.correct],
    )
