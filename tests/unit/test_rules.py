import pytest

from classificador.classification.model import Classification, DescriptionToClassify, RawLabel
from classificador.classification.rules import resolve
from classificador.domain.categories import AccountingCategory as C

BATCH = [
    DescriptionToClassify("pag ifood", "PAG*IFOOD", "debito"),
    DescriptionToClassify("uber trip", "UBER *TRIP", "debito"),
    DescriptionToClassify("salario acme", "SALARIO ACME", "credito"),
]


def test_resposta_valida_e_confiante() -> None:
    labels = [
        RawLabel(0, "alimentacao", 0.97),
        RawLabel(1, "transporte", 0.912),
        RawLabel(2, "salario_receitas", 0.8),
    ]

    assert resolve(BATCH, labels, min_confidence=0.6) == [
        Classification("pag ifood", C.ALIMENTACAO, 0.97, False),
        Classification("uber trip", C.TRANSPORTE, 0.91, False),
        Classification("salario acme", C.SALARIO_RECEITAS, 0.8, False),
    ]


def test_categoria_inventada_vira_outros_para_revisao() -> None:
    [result, *_] = resolve(BATCH, [RawLabel(0, "delivery", 0.99)], min_confidence=0.6)

    assert result == Classification("pag ifood", C.OUTROS, 0.0, True)


def test_confianca_baixa_vira_outros_mas_guarda_a_confianca() -> None:
    [result, *_] = resolve(BATCH, [RawLabel(0, "alimentacao", 0.41)], min_confidence=0.6)

    assert result == Classification("pag ifood", C.OUTROS, 0.41, True)


@pytest.mark.parametrize("confidence", [-0.1, 1.5, float("nan"), float("inf")])
def test_confianca_fora_de_0_a_1(confidence: float) -> None:
    [result, *_] = resolve(BATCH, [RawLabel(0, "alimentacao", confidence)], min_confidence=0.6)

    assert result == Classification("pag ifood", C.OUTROS, 0.0, True)


def test_itens_faltando_indices_fora_do_lote_e_repetidos() -> None:
    labels = [
        RawLabel(7, "lazer", 0.9),  # fora do lote
        RawLabel(1, "transporte", 0.9),
        RawLabel(1, "lazer", 0.9),  # repetido: vale o primeiro
    ]

    result = resolve(BATCH, labels, min_confidence=0.6)

    assert [r.category for r in result] == [C.OUTROS, C.TRANSPORTE, C.OUTROS]
    assert [r.needs_review for r in result] == [True, False, True]


def test_outros_com_confianca_alta_ainda_vai_para_revisao() -> None:
    [result, *_] = resolve(BATCH, [RawLabel(0, "outros", 0.95)], min_confidence=0.6)

    assert result == Classification("pag ifood", C.OUTROS, 0.95, True)


def test_resposta_vazia_devolve_um_fallback_por_item() -> None:
    result = resolve(BATCH, [], min_confidence=0.6)

    assert [r.normalized for r in result] == ["pag ifood", "uber trip", "salario acme"]
    assert all(r.category is C.OUTROS and r.needs_review for r in result)
