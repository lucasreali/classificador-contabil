from pydantic import Field, PostgresDsn, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Configuração lida das variáveis de ambiente, validada na subida: falha cedo e com
    mensagem clara, em vez de quebrar no meio de uma importação."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore", frozen=True)

    database_url: PostgresDsn
    rabbitmq_url: str = Field(pattern=r"^amqps?://")

    # Upload: o arquivo inteiro é gravado numa transação só, então há um teto.
    max_upload_bytes: int = Field(default=100 * 1024 * 1024, gt=0)
    # Todas as linhas inválidas são contadas; só as primeiras têm o detalhe guardado.
    max_stored_errors: int = Field(default=1_000, ge=0)

    classification_queue: str = "classifications"
    # Espera antes de cada retentativa (5 s, 30 s, 2 min). Esgotadas, a mensagem vai para a DLQ.
    retry_delays_ms: tuple[int, ...] = (5_000, 30_000, 120_000)

    # Relay do outbox: avisado logo após cada upload e, como rede de segurança, por polling.
    outbox_poll_interval_s: float = Field(default=2.0, gt=0)
    outbox_batch_size: int = Field(default=100, gt=0)
    # Com o broker fora, a publicação não pode prender o relay para sempre.
    publish_timeout_s: float = Field(default=5.0, gt=0)

    # Opcional: sem chave, o sistema sobe e importa, mas não classifica.
    gemini_api_key: SecretStr | None = None
    gemini_model: str = "gemini-3.5-flash-lite"
    # Abaixo do RPM da cota gratuita: espaçar do lado do cliente sai mais barato que tomar 429.
    gemini_requests_per_minute: float = Field(default=10, gt=0)
    gemini_timeout_s: float = Field(default=60, gt=0)

    # Descrições distintas por chamada ao LLM: menos chamadas, mas resposta maior.
    classification_batch_size: int = Field(default=100, gt=0, le=500)
    # Teto de chamadas por pedido de classificação (somando retentativas). Atingido, a
    # importação termina como `partial` e o resto fica sem categoria.
    max_llm_calls_per_import: int = Field(default=50, gt=0)
    # Abaixo disso, a categoria vira "outros" e a transação vai para revisão.
    min_confidence: float = Field(default=0.6, ge=0, le=1)
    # Linhas por UPDATE ao aplicar as categorias (uma transação por faixa de ids).
    apply_batch_rows: int = Field(default=50_000, gt=0)

    @property
    def classification_enabled(self) -> bool:
        return self.gemini_api_key is not None and bool(self.gemini_api_key.get_secret_value())
