import io
from datetime import date

import pytest

from classificador.domain.transactions import InvalidRow, ValidTransaction
from classificador.imports.csv_reader import CsvFormatError, read_rows


def rows(content: str) -> list[ValidTransaction | InvalidRow]:
    return list(read_rows(io.StringIO(content)))


def test_colunas_em_qualquer_ordem_e_maiusculas() -> None:
    [result] = rows("Amount,DESCRIPTION,date\n-10.00,Mercado,2024-03-01\n")

    assert result == ValidTransaction(1, date(2024, 3, 1), "Mercado", -1000, None)


def test_separador_ponto_e_virgula_com_valor_brasileiro() -> None:
    result = rows("date;description;amount\n01/03/2024;Mercado;-1.234,56\n")

    assert isinstance(result[0], ValidTransaction)
    assert result[0].amount_cents == -123456


def test_descricao_com_virgula_aspas_e_quebra_de_linha() -> None:
    content = 'date,description,amount\n2024-03-01,"Restaurante ""Bom"", SP\nfilial 2",-1\n'

    [result] = rows(content)

    assert isinstance(result, ValidTransaction)
    assert result.description == 'Restaurante "Bom", SP filial 2'


def test_linhas_vazias_sao_ignoradas_e_nao_contam_na_numeracao() -> None:
    result = rows("date,description,amount\n\n2024-03-01,a,1\n,,\n2024-02-30,b,1\n")

    assert [r.row_number for r in result] == [1, 2]
    assert isinstance(result[1], InvalidRow)


def test_linha_com_colunas_a_menos_vira_linha_invalida() -> None:
    [result] = rows("date,description,amount\n2024-03-01\n")

    assert isinstance(result, InvalidRow)
    assert {error.field for error in result.errors} == {"description", "amount"}


def test_external_id_opcional_e_colunas_extras_ignoradas() -> None:
    [result] = rows("external_id,date,description,amount,saldo\nTX-1,2024-03-01,a,1,99\n")

    assert isinstance(result, ValidTransaction)
    assert result.external_id == "TX-1"


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("", "arquivo vazio"),
        ("date,amount\n2024-03-01,1\n", "colunas obrigatórias ausentes: description"),
        ('date,description,amount\n2024-03-01,"sem fechar,1\n', "CSV malformado"),
    ],
)
def test_arquivo_inutilizavel(content: str, message: str) -> None:
    with pytest.raises(CsvFormatError, match=message):
        rows(content)


def test_arquivo_que_nao_e_utf8() -> None:
    raw = "date,description,amount\n2024-03-01,Farmácia,1\n".encode("latin-1")
    text = io.TextIOWrapper(io.BytesIO(raw), encoding="utf-8-sig")

    with pytest.raises(CsvFormatError, match="UTF-8"):
        list(read_rows(text))


def test_bom_no_inicio_do_arquivo() -> None:
    raw = "date,description,amount\n2024-03-01,a,1\n".encode("utf-8-sig")
    text = io.TextIOWrapper(io.BytesIO(raw), encoding="utf-8-sig")

    assert isinstance(next(read_rows(text)), ValidTransaction)
