"""Avaliação do classificador com o Gemini de verdade contra o conjunto rotulado à mão.

    GEMINI_API_KEY=... uv run python eval/run_eval.py          # grava eval/resultado.md
    GEMINI_API_KEY=... uv run python eval/run_eval.py --check  # e falha abaixo do limite

Usa o mesmo adapter, o mesmo prompt e as mesmas regras (confiança mínima, fallback para
"outros") do sistema: o número medido é o do caminho de produção, não de um atalho.
"""

import argparse
import asyncio
import csv
import itertools
import os
import sys
import tomllib
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from classificador.classification.gemini import GeminiClassifier
from classificador.classification.model import DescriptionToClassify
from classificador.classification.rules import resolve
from classificador.config import Settings
from classificador.domain.categories import LABELS, AccountingCategory
from classificador.evaluation import Prediction, Report, evaluate

HERE = Path(__file__).parent
SHORT = {
    AccountingCategory.ALIMENTACAO: "ali",
    AccountingCategory.TRANSPORTE: "tra",
    AccountingCategory.MORADIA: "mor",
    AccountingCategory.SAUDE: "sau",
    AccountingCategory.LAZER: "laz",
    AccountingCategory.EDUCACAO: "edu",
    AccountingCategory.IMPOSTOS_TAXAS: "imp",
    AccountingCategory.TRANSFERENCIAS: "tsf",
    AccountingCategory.SALARIO_RECEITAS: "sal",
    AccountingCategory.COMPRAS: "com",
    AccountingCategory.SERVICOS_FINANCEIROS: "fin",
    AccountingCategory.OUTROS: "out",
}


@dataclass(frozen=True)
class Labeled:
    description: str
    amount: float
    expected: AccountingCategory


@dataclass(frozen=True)
class RunInfo:
    model: str
    prompt_version: str
    batch_size: int
    min_confidence: float
    llm_calls: int
    limit: float
    finished_at: datetime


def load(path: Path) -> list[Labeled]:
    with path.open(newline="") as file:
        return [
            Labeled(row["descricao"], float(row["valor"]), AccountingCategory(row["categoria"]))
            for row in csv.DictReader(file)
        ]


async def classify(
    items: list[Labeled], classifier: GeminiClassifier, batch_size: int, min_confidence: float
) -> tuple[list[Prediction], int]:
    predictions: list[Prediction] = []
    calls = 0
    for chunk in itertools.batched(items, batch_size):
        batch = [
            DescriptionToClassify(
                item.description, item.description, "credito" if item.amount >= 0 else "debito"
            )
            for item in chunk
        ]
        labels = await classifier.classify(batch)
        calls += 1
        for item, result in zip(chunk, resolve(batch, labels, min_confidence), strict=True):
            predictions.append(
                Prediction(
                    item.description,
                    item.expected,
                    result.category,
                    result.confidence,
                    result.needs_review,
                )
            )
    return predictions, calls


def pct(value: float) -> str:
    return f"{value * 100:.1f}%"


def render(report: Report, info: RunInfo) -> str:
    status = "acima" if report.accuracy >= info.limit else "ABAIXO"
    lines = [
        "# Resultado da avaliação",
        "",
        "Gerado por `eval/run_eval.py` com o Gemini de verdade. Não edite à mão.",
        "",
        "| | |",
        "|---|---|",
        f"| Data (UTC) | {info.finished_at:%Y-%m-%d %H:%M} |",
        f"| Modelo | `{info.model}` |",
        f"| Versão do prompt | `{info.prompt_version}` |",
        f"| Lançamentos | {report.total} ([`rotulados.csv`](rotulados.csv)) |",
        f"| Chamadas ao LLM | {info.llm_calls} (lotes de {info.batch_size}) |",
        f"| Confiança mínima | {info.min_confidence} |",
        "",
        "## Resumo",
        "",
        "| Métrica | Valor |",
        "|---|---:|",
        f"| **Acurácia geral** | **{pct(report.accuracy)}** ({report.correct}/{report.total}) |",
        f"| Enviados para revisão | {pct(report.review_rate)} |",
        f"| Acurácia do que é aplicado sem revisão | {pct(report.auto_accepted_accuracy)}"
        f" ({report.auto_accepted_correct}/{report.auto_accepted}) |",
        f"| Limite do CI ([`limite.toml`](limite.toml)) | {pct(info.limit)}: {status} |",
        "",
        "Um lançamento enviado para revisão conta como erro na acurácia geral, a menos que o"
        " gabarito seja `outros`.",
        "",
        "## Por categoria",
        "",
        "| Categoria | Lançamentos | Acertos | Acurácia |",
        "|---|---:|---:|---:|",
    ]
    for score in report.per_category:
        lines.append(
            f"| {LABELS[score.category]} | {score.support} | {score.correct}"
            f" | {pct(score.accuracy)} |"
        )
    header = " | ".join(SHORT[c] for c in AccountingCategory)
    lines += [
        "",
        "## Matriz de confusão",
        "",
        "Linhas: categoria do gabarito. Colunas: categoria prevista.",
        "",
        f"| | {header} |",
        "|---|" + "---:|" * len(AccountingCategory),
    ]
    for expected in AccountingCategory:
        cells = " | ".join(
            str(report.confusion[expected][predicted] or "·") for predicted in AccountingCategory
        )
        lines.append(f"| **{SHORT[expected]}** | {cells} |")
    lines += [
        "",
        "Legenda: " + ", ".join(f"`{SHORT[c]}` {LABELS[c]}" for c in AccountingCategory) + ".",
        "",
        "## Erros",
        "",
        "| Descrição | Gabarito | Previsto | Confiança | Revisão |",
        "|---|---|---|---:|:-:|",
    ]
    for error in sorted(report.errors, key=lambda e: (e.expected.value, e.description)):
        lines.append(
            f"| `{error.description}` | {LABELS[error.expected]} | {LABELS[error.predicted]}"
            f" | {error.confidence:.2f} | {'sim' if error.needs_review else ''} |"
        )
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--check", action="store_true", help="falha abaixo do limite")
    parser.add_argument("--data", type=Path, default=HERE / "rotulados.csv")
    parser.add_argument("--out", type=Path, default=HERE / "resultado.md")
    parser.add_argument("--batch-size", type=int, default=100)
    args = parser.parse_args()

    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        print("GEMINI_API_KEY não definida: a avaliação usa o Gemini de verdade.", file=sys.stderr)
        return 2

    defaults = Settings.model_fields
    model = os.environ.get("GEMINI_MODEL", defaults["gemini_model"].default)
    min_confidence = float(os.environ.get("MIN_CONFIDENCE", defaults["min_confidence"].default))
    limit = float(tomllib.loads((HERE / "limite.toml").read_text())["min_accuracy"])

    classifier = GeminiClassifier.create(
        api_key=api_key,
        model=model,
        requests_per_minute=float(
            os.environ.get(
                "GEMINI_REQUESTS_PER_MINUTE", defaults["gemini_requests_per_minute"].default
            )
        ),
        timeout_s=120,
    )
    items = load(args.data)
    predictions, calls = asyncio.run(classify(items, classifier, args.batch_size, min_confidence))
    report = evaluate(predictions)
    info = RunInfo(
        model,
        classifier.prompt_version,
        args.batch_size,
        min_confidence,
        calls,
        limit,
        datetime.now(UTC),
    )
    args.out.write_text(render(report, info))

    print(
        f"acurácia {report.accuracy:.1%} ({report.correct}/{report.total}),"
        f" revisão {report.review_rate:.1%}, limite {limit:.0%} -> {args.out}"
    )
    if args.check and report.accuracy < limit:
        print(f"acurácia abaixo do limite de {limit:.0%}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
