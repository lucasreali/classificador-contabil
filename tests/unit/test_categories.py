import re
from pathlib import Path

from classificador.domain.categories import CRITERIA, LABELS, AccountingCategory

MIGRATION = (
    Path(__file__).parents[2] / "src/classificador/db/migrations/versions/0001_schema_inicial.py"
)


def test_enum_do_python_igual_ao_enum_do_banco() -> None:
    sql = MIGRATION.read_text()
    block = re.search(r"CREATE TYPE accounting_category AS ENUM \((.*?)\);", sql, re.S)
    assert block is not None

    assert re.findall(r"'(\w+)'", block.group(1)) == [c.value for c in AccountingCategory]


def test_toda_categoria_tem_rotulo_e_criterio() -> None:
    assert set(LABELS) == set(AccountingCategory)
    assert set(CRITERIA) == set(AccountingCategory)
