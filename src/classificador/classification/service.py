import itertools
import logging

from classificador.classification.ports import (
    ClassificationRepository,
    LlmClassifier,
    RunSummary,
)
from classificador.classification.rules import fallback, resolve
from classificador.domain.events import ClassificationRequest

logger = logging.getLogger(__name__)


class ClassificationService:
    """Classifica uma importação:

    1. pega as descrições distintas que faltam no cache (o resto já está pago);
    2. manda ao LLM em lotes, até o teto de chamadas por importação;
    3. cada lote vai para o cache assim que volta, então o cache também é o checkpoint:
       uma retentativa depois de uma queda não paga de novo o que já foi classificado;
    4. aplica o cache às transações com UPDATE ... FROM no banco.
    """

    def __init__(
        self,
        repository: ClassificationRepository,
        llm: LlmClassifier,
        *,
        batch_size: int,
        max_calls_per_import: int,
        min_confidence: float,
    ) -> None:
        self._repo = repository
        self._llm = llm
        self._batch_size = batch_size
        self._max_calls = max_calls_per_import
        self._min_confidence = min_confidence

    async def classify_import(self, request: ClassificationRequest) -> RunSummary | None:
        """None se a importação não existe. Falhas transitórias do LLM sobem como
        LlmUnavailableError para quem chamou decidir entre retry e DLQ."""
        import_id = request.import_id
        claim = await self._repo.claim(import_id)
        if claim is None:
            return None

        version, model = self._llm.prompt_version, self._llm.model
        work = await self._repo.pending(import_id, version, request.ignore_cache)

        # Descrição que só tinha números e pontuação: nada para perguntar ao modelo.
        empty = [item for item in work.to_classify if not item.normalized]
        if empty:
            await self._repo.save(
                import_id,
                [fallback(item) for item in empty],
                prompt_version=version,
                model=model,
                from_llm_call=False,
            )

        todo = [item for item in work.to_classify if item.normalized]
        calls = claim.llm_calls_so_far
        done = 0
        for batch in itertools.batched(todo, self._batch_size):
            if calls >= self._max_calls:
                logger.warning(
                    "importação %s: teto de %d chamadas atingido, %d descrições sem categoria",
                    import_id,
                    self._max_calls,
                    len(todo) - done,
                )
                break
            labels = await self._llm.classify(batch)
            calls += 1
            results = resolve(batch, labels, self._min_confidence)
            await self._repo.save(
                import_id, results, prompt_version=version, model=model, from_llm_call=True
            )
            done += len(batch)

        counts = await self._repo.apply(import_id)
        summary = RunSummary(
            status="partial" if done < len(todo) else "completed",
            distinct_descriptions=work.distinct_descriptions,
            cache_hits=work.cache_hits,
            llm_calls=calls,
            classified_rows=counts.classified_rows,
            needs_review_rows=counts.needs_review_rows,
            prompt_version=version,
            model=model,
        )
        await self._repo.finish(import_id, summary)
        return summary
