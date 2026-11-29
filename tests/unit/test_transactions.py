from datetime import date

import pytest

from classificador.domain.transactions import (
    InvalidRow,
    ValidTransaction,
    missing_columns,
    parse_amount_cents,
    parse_date,
    validate_row,
)


@pytest.mark.parametrize(
    ("raw", "cents"),
    [
        ("-150.75", -15075),
        ("150.7", 15070),
        ("150", 15000),
        ("+10.00", 1000),
        ("-1.234,56", -123456),
        ("1234,5", 123450),
        ("1.234", 123400),
        ("10.123", 1012300),
        ("1.234.567,89", 123456789),
        ("0.29", 29),  # em float, 0.29 * 100 = 28.999999999999996
    ],
)
def test_parse_amount_cents_aceita_os_dois_formatos(raw: str, cents: int) -> None:
    assert parse_amount_cents(raw) == cents


@pytest.mark.parametrize(
    "raw", ["", "abc", "12,50,00", "1.23.4", "1,234.56", "R$ 10,00", "--5", "1e3"]
)
def test_parse_amount_cents_recusa_formatos_ambiguos_ou_invalidos(raw: str) -> None:
    assert parse_amount_cents(raw) is None


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("2024-03-15", date(2024, 3, 15)),
        ("15/03/2024", date(2024, 3, 15)),
        ("29/02/2024", date(2024, 2, 29)),
        ("2024-02-30", None),
        ("29/02/2023", None),
        ("2024/03/15", None),
        ("15-03-2024", None),
        ("", None),
    ],
)
def test_parse_date(raw: str, expected: date | None) -> None:
    assert parse_date(raw) == expected


def test_linha_valida_normaliza_espacos_da_descricao() -> None:
    result = validate_row(
        7,
        {
            "date": " 2024-03-15 ",
            "description": "  PAG*IFOOD   SAO PAULO ",
            "amount": "-45,90",
            "external_id": "",
        },
    )

    assert result == ValidTransaction(7, date(2024, 3, 15), "PAG*IFOOD SAO PAULO", -4590, None)


def test_linha_com_tres_problemas_reporta_os_tres() -> None:
    result = validate_row(3, {"date": "2024-02-30", "description": " ", "amount": "12,50,00"})

    assert isinstance(result, InvalidRow)
    assert [error.field for error in result.errors] == ["date", "description", "amount"]


def test_campos_ausentes_viram_erros_e_nao_excecao() -> None:
    result = validate_row(1, {"date": None, "description": None, "amount": None})

    assert isinstance(result, InvalidRow)
    assert len(result.errors) == 3


def test_valor_do_erro_e_truncado() -> None:
    result = validate_row(1, {"date": "x" * 1000, "description": "a", "amount": "1"})

    assert isinstance(result, InvalidRow)
    assert len(result.errors[0].value) == 200


def test_descricao_longa_demais() -> None:
    result = validate_row(1, {"date": "2024-01-01", "description": "a" * 501, "amount": "1"})

    assert isinstance(result, InvalidRow)
    assert result.errors[0].field == "description"


def test_missing_columns() -> None:
    assert missing_columns(["description", "date", "external_id"]) == ["amount"]
