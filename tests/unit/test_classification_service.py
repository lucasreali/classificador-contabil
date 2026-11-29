from uuid import uuid4

import pytest

from classificador.classification.model import DescriptionToClassify, RawLabel
from classificador.classification.ports import LlmUnavailableError
from classificador.classification.service import ClassificationService
from classificador.domain.categories import AccountingCategory as C
from classificador.domain.events import ClassificationRequest

from .classification_fakes import FakeLlm, InMemoryClassificationRepository

KNOWN = {
    "pag ifood": "alimentacao",
    "uber trip": "transporte",
    "netflix com": "lazer",
    "drogasil": "saude",
    "posto shell": "transporte",
}


def confident(item: DescriptionToClassify) -> RawLabel:
    return RawLabel(0, KNOWN.get(item.normalized, "outros"), 0.95)


def make(
    repo: InMemoryClassificationRepository,
    llm: FakeLlm,
    *,
    batch_size: int = 2,
    max_calls: int = 100,
) -> ClassificationService:
    return ClassificationService(
        repo, llm, batch_size=batch_size, max_calls_per_import=max_calls, min_confidence=0.6
    )


def new_import(
    repo: InMemoryClassificationRepository, descriptions: list[str]
) -> ClassificationRequest:
    import_id = uuid4()
    repo.transactions[import_id] = descriptions
    return ClassificationRequest(import_id=import_id)


async def test_cada_descricao_distinta_vai_ao_llm_uma_vez_em_lotes() -> None:
    repo, llm = InMemoryClassificationRepository(), FakeLlm(confident)
    # 1.000 transações, 5 descrições distintas.
    request = new_import(repo, list(KNOWN) * 200)

    summary = await make(repo, llm, batch_size=2).classify_import(request)

    assert summary is not None
    assert sorted(d for batch in llm.batches for d in batch) == sorted(KNOWN)
    assert [len(batch) for batch in llm.batches] == [2, 2, 1]
    assert (summary.status, summary.distinct_descriptions, summary.llm_calls) == ("completed", 5, 3)
    assert (summary.classified_rows, summary.needs_review_rows) == (1_000, 0)
    assert repo.cache["pag ifood"].result.category is C.ALIMENTACAO


async def test_segunda_importacao_com_as_mesmas_descricoes_nao_chama_o_llm() -> None:
    repo, llm = InMemoryClassificationRepository(), FakeLlm(confident)
    service = make(repo, llm)
    await service.classify_import(new_import(repo, list(KNOWN)))
    calls_before = len(llm.batches)

    summary = await service.classify_import(new_import(repo, ["pag ifood", "uber trip"]))

    assert summary is not None
    assert len(llm.batches) == calls_before
    assert (summary.cache_hits, summary.llm_calls, summary.status) == (2, 0, "completed")


async def test_nova_versao_do_prompt_reclassifica_o_cache_antigo() -> None:
    repo = InMemoryClassificationRepository()
    await make(repo, FakeLlm(confident, version="v1")).classify_import(
        new_import(repo, ["pag ifood"])
    )
    llm_v2 = FakeLlm(confident, version="v2")

    await make(repo, llm_v2).classify_import(new_import(repo, ["pag ifood"]))

    assert llm_v2.batches == [["pag ifood"]]
    assert repo.cache["pag ifood"].prompt_version == "v2"


async def test_teto_de_chamadas_termina_como_partial() -> None:
    repo, llm = InMemoryClassificationRepository(), FakeLlm(confident)
    request = new_import(repo, list(KNOWN))

    summary = await make(repo, llm, batch_size=2, max_calls=2).classify_import(request)

    assert summary is not None
    assert len(llm.batches) == 2
    assert (summary.status, summary.llm_calls, summary.classified_rows) == ("partial", 2, 4)


async def test_retentativa_nao_paga_de_novo_o_que_ja_estava_no_cache() -> None:
    repo, llm = InMemoryClassificationRepository(), FakeLlm(confident)
    llm.fail_on_call = 2
    request = new_import(repo, list(KNOWN))
    service = make(repo, llm, batch_size=2, max_calls=3)

    with pytest.raises(LlmUnavailableError):
        await service.classify_import(request)
    summary = await service.classify_import(request)

    assert summary is not None
    # 1º lote na tentativa 1; os outros 3 itens em 2 lotes na tentativa 2.
    assert [len(batch) for batch in llm.batches] == [2, 2, 1]
    # O teto vale para o pedido inteiro, somando as tentativas.
    assert (summary.llm_calls, summary.status) == (3, "completed")


async def test_reclassificacao_ignora_o_cache_anterior_ao_pedido() -> None:
    repo, llm = InMemoryClassificationRepository(), FakeLlm(confident)
    request = new_import(repo, ["pag ifood", "uber trip"])
    await make(repo, llm).classify_import(request)

    repo.request_reclassification(request.import_id)
    forced = ClassificationRequest(import_id=request.import_id, ignore_cache=True)
    summary = await make(repo, llm).classify_import(forced)

    assert summary is not None
    assert (summary.cache_hits, summary.llm_calls) == (0, 1)
    assert llm.batches[-1] == ["pag ifood", "uber trip"]


async def test_resposta_ruim_vira_outros_para_revisao_sem_derrubar_o_lote() -> None:
    def flaky(item: DescriptionToClassify) -> RawLabel | None:
        return {
            "pag ifood": RawLabel(0, "alimentacao", 0.95),
            "uber trip": RawLabel(0, "mobilidade", 0.99),  # fora do enum
            "netflix com": RawLabel(0, "lazer", 0.3),  # pouca confiança
        }.get(item.normalized)  # drogasil: o modelo não devolveu

    repo = InMemoryClassificationRepository()
    request = new_import(repo, ["pag ifood", "uber trip", "netflix com", "drogasil"])

    summary = await make(repo, FakeLlm(flaky), batch_size=10).classify_import(request)

    assert summary is not None
    assert (summary.classified_rows, summary.needs_review_rows) == (4, 3)
    assert {d: e.result.category for d, e in repo.cache.items()} == {
        "pag ifood": C.ALIMENTACAO,
        "uber trip": C.OUTROS,
        "netflix com": C.OUTROS,
        "drogasil": C.OUTROS,
    }


async def test_descricao_sem_letras_nao_vai_ao_llm() -> None:
    repo, llm = InMemoryClassificationRepository(), FakeLlm(confident)
    request = new_import(repo, ["", "pag ifood"])

    summary = await make(repo, llm).classify_import(request)

    assert llm.batches == [["pag ifood"]]
    assert repo.cache[""].result.needs_review
    assert summary is not None
    assert summary.llm_calls == 1


async def test_importacao_inexistente() -> None:
    repo, llm = InMemoryClassificationRepository(), FakeLlm(confident)

    assert await make(repo, llm).classify_import(ClassificationRequest(import_id=uuid4())) is None
    assert llm.batches == []
