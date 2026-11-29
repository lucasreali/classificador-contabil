from pydantic import Field, PostgresDsn, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Configuração lida das variáveis de ambiente, validada na subida: falha cedo e com
    mensagem clara, em vez de quebrar no meio de uma importação."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore", frozen=True)

    database_url: PostgresDsn
    rabbitmq_url: str = Field(pattern=r"^amqps?://")

    # Opcional: sem chave, o sistema sobe e importa, mas não classifica.
    gemini_api_key: SecretStr | None = None

    @property
    def classification_enabled(self) -> bool:
        return self.gemini_api_key is not None and bool(self.gemini_api_key.get_secret_value())
