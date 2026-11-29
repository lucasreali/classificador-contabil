import pytest
from pydantic import ValidationError

from classificador.config import Settings

BASE = {
    "DATABASE_URL": "postgresql://user:pass@localhost:5432/db",
    "RABBITMQ_URL": "amqp://user:pass@localhost:5672",
}


def load(monkeypatch: pytest.MonkeyPatch, **env: str) -> Settings:
    for name in ("GEMINI_API_KEY", *BASE):
        monkeypatch.delenv(name, raising=False)
    for name, value in {**BASE, **env}.items():
        monkeypatch.setenv(name, value)
    return Settings(_env_file=None)


def test_sem_chave_do_gemini_a_classificacao_fica_desligada(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert load(monkeypatch).classification_enabled is False


def test_chave_vazia_conta_como_ausente(monkeypatch: pytest.MonkeyPatch) -> None:
    assert load(monkeypatch, GEMINI_API_KEY="").classification_enabled is False


def test_com_chave_a_classificacao_fica_ligada_e_a_chave_nao_aparece_no_repr(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = load(monkeypatch, GEMINI_API_KEY="segredo-123")

    assert settings.classification_enabled is True
    assert "segredo-123" not in repr(settings)


def test_url_do_rabbitmq_invalida_falha_na_subida(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ValidationError, match="rabbitmq_url"):
        load(monkeypatch, RABBITMQ_URL="http://localhost:5672")
