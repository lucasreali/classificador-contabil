"""Leitura do CSV em stream: uma linha por vez, sem carregar o arquivo em memória."""

import csv
from collections.abc import Iterator
from typing import TextIO

from classificador.domain.transactions import (
    OPTIONAL_COLUMNS,
    REQUIRED_COLUMNS,
    RowResult,
    missing_columns,
    validate_row,
)


class CsvFormatError(Exception):
    """O arquivo inteiro é inutilizável (cabeçalho, aspas, codificação). Diferente de uma
    linha inválida, que é contada e reportada sem derrubar a importação."""


def read_rows(text: TextIO) -> Iterator[RowResult]:
    """Valida cada linha conforme lê. Separador `,` ou `;`, decidido pelo cabeçalho."""
    try:
        header_line = text.readline()
        if not header_line.strip():
            raise CsvFormatError("arquivo vazio")
        delimiter = ";" if header_line.count(";") > header_line.count(",") else ","
        header = [
            column.strip().lower()
            for column in next(csv.reader([header_line], delimiter=delimiter))
        ]
        missing = missing_columns(header)
        if missing:
            raise CsvFormatError(f"colunas obrigatórias ausentes: {', '.join(missing)}")

        known = set(REQUIRED_COLUMNS) | set(OPTIONAL_COLUMNS)
        positions = {column: index for index, column in enumerate(header) if column in known}

        # strict: aspas não fechadas viram erro em vez de engolir o resto do arquivo.
        reader = csv.reader(text, delimiter=delimiter, strict=True)
        row_number = 0
        for fields in reader:
            if not any(field.strip() for field in fields):
                continue
            row_number += 1
            raw = {
                column: fields[index] if index < len(fields) else None
                for column, index in positions.items()
            }
            yield validate_row(row_number, raw)
    except csv.Error as error:
        raise CsvFormatError(f"CSV malformado: {error}") from error
    except UnicodeDecodeError as error:
        raise CsvFormatError("o arquivo precisa estar em UTF-8") from error
