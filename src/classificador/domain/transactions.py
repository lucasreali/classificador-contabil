"""Validação de uma linha de extrato. Python puro, sem framework nem banco.

Formatos aceitos, os dois comuns em extratos brasileiros exportados:
- data: `2024-03-15` ou `15/03/2024`;
- valor: `-1234.56` (ponto decimal) ou `-1.234,56` (vírgula decimal, ponto de milhar).
Dinheiro vira centavos inteiros sem passar por float.
"""

import re
from dataclasses import dataclass
from datetime import date

MAX_DESCRIPTION_LENGTH = 500
MAX_EXTERNAL_ID_LENGTH = 64
# Bem abaixo do limite de bigint; acima disso é quase certo erro de digitação ou de formato.
MAX_ABS_CENTS = 10**13
MAX_ERROR_VALUE_LENGTH = 200

REQUIRED_COLUMNS = ("date", "description", "amount")
OPTIONAL_COLUMNS = ("external_id",)

_ISO_DATE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_BR_DATE = re.compile(r"^(\d{2})/(\d{2})/(\d{4})$")
# Ponto decimal: 1234 | 1234.5 | 1234.56
_DOT_DECIMAL = re.compile(r"^([+-]?)(\d+)(?:\.(\d{1,2}))?$")
# Vírgula decimal, milhar opcional com ponto: 1234,56 | 1.234,56 | 1.234.567
_COMMA_DECIMAL = re.compile(r"^([+-]?)(\d{1,3}(?:\.\d{3})+|\d+)(?:,(\d{1,2}))?$")


@dataclass(frozen=True, slots=True)
class ValidTransaction:
    row_number: int
    occurred_on: date
    description: str
    amount_cents: int
    external_id: str | None


@dataclass(frozen=True, slots=True)
class FieldError:
    field: str
    value: str
    reason: str


@dataclass(frozen=True, slots=True)
class InvalidRow:
    row_number: int
    errors: tuple[FieldError, ...]


RowResult = ValidTransaction | InvalidRow


def missing_columns(header: list[str]) -> list[str]:
    return [column for column in REQUIRED_COLUMNS if column not in header]


def validate_row(row_number: int, raw: dict[str, str | None]) -> RowResult:
    """Valida todos os campos de uma vez: a linha com 3 problemas reporta os 3."""
    errors: list[FieldError] = []

    raw_date = (raw.get("date") or "").strip()
    occurred_on = parse_date(raw_date)
    if occurred_on is None:
        errors.append(_error("date", raw_date, "data inválida, use YYYY-MM-DD ou DD/MM/AAAA"))

    description = " ".join((raw.get("description") or "").split())
    if not description:
        errors.append(_error("description", description, "descrição obrigatória"))
    elif len(description) > MAX_DESCRIPTION_LENGTH:
        errors.append(
            _error("description", description, f"mais de {MAX_DESCRIPTION_LENGTH} caracteres")
        )

    raw_amount = (raw.get("amount") or "").strip()
    amount_cents = parse_amount_cents(raw_amount)
    if amount_cents is None:
        errors.append(_error("amount", raw_amount, "valor inválido, use -1234.56 ou -1.234,56"))
    elif abs(amount_cents) >= MAX_ABS_CENTS:
        errors.append(_error("amount", raw_amount, "valor fora do intervalo aceito"))

    external_id = (raw.get("external_id") or "").strip() or None
    if external_id is not None and len(external_id) > MAX_EXTERNAL_ID_LENGTH:
        errors.append(
            _error("external_id", external_id, f"mais de {MAX_EXTERNAL_ID_LENGTH} caracteres")
        )

    if errors or occurred_on is None or amount_cents is None:
        return InvalidRow(row_number, tuple(errors))
    return ValidTransaction(row_number, occurred_on, description, amount_cents, external_id)


def parse_date(value: str) -> date | None:
    if match := _ISO_DATE.match(value):
        year, month, day = match.groups()
    elif match := _BR_DATE.match(value):
        day, month, year = match.groups()
    else:
        return None
    try:
        # date() rejeita 30/02 e 31/04: a regex só garante o formato.
        return date(int(year), int(month), int(day))
    except ValueError:
        return None


def parse_amount_cents(value: str) -> int | None:
    """`-1.234,56` -> -123456. Um ponto seguido de 1 ou 2 dígitos é decimal (`12.5`,
    `12.50`); seguido de grupos de 3 dígitos é separador de milhar (`1.234` = mil e
    duzentos e trinta e quatro reais)."""
    if match := _DOT_DECIMAL.match(value):
        sign, integer, fraction = match.groups()
    elif match := _COMMA_DECIMAL.match(value):
        sign, integer, fraction = match.groups()
        integer = integer.replace(".", "")
    else:
        return None
    cents = int(integer) * 100 + int((fraction or "").ljust(2, "0"))
    return -cents if sign == "-" else cents


def _error(field: str, value: str, reason: str) -> FieldError:
    return FieldError(field, value[:MAX_ERROR_VALUE_LENGTH], reason)
