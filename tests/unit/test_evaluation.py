from classificador.domain.categories import AccountingCategory as C
from classificador.evaluation import Prediction, evaluate


def p(expected: C, predicted: C, review: bool = False) -> Prediction:
    return Prediction("x", expected, predicted, 0.9, review)


def test_metricas() -> None:
    report = evaluate(
        [
            p(C.ALIMENTACAO, C.ALIMENTACAO),
            p(C.ALIMENTACAO, C.LAZER),
            p(C.TRANSPORTE, C.TRANSPORTE),
            p(C.TRANSPORTE, C.OUTROS, review=True),
        ]
    )

    assert (report.total, report.correct, report.accuracy) == (4, 2, 0.5)
    assert report.review_rate == 0.25
    # Dos 3 aplicados sem revisão, 2 corretos.
    assert round(report.auto_accepted_accuracy, 4) == round(2 / 3, 4)
    scores = {s.category: (s.support, s.correct) for s in report.per_category}
    assert scores[C.ALIMENTACAO] == (2, 1)
    assert scores[C.SAUDE] == (0, 0)
    assert report.confusion[C.ALIMENTACAO][C.LAZER] == 1
    assert len(report.errors) == 2


def test_conjunto_vazio_nao_divide_por_zero() -> None:
    report = evaluate([])

    assert (report.accuracy, report.review_rate, report.auto_accepted_accuracy) == (0, 0, 0)
