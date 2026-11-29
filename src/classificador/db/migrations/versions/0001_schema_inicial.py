"""Schema inicial: importações, transações, erros, outbox e classificação.

Revision ID: 0001
Revises:
"""

from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
    -- Enum fechado: o banco recusa qualquer categoria fora da lista, mesmo que um bug
    -- no código deixe passar. Os rótulos de exibição (com acento) ficam no Python.
    CREATE TYPE accounting_category AS ENUM (
        'alimentacao', 'transporte', 'moradia', 'saude', 'lazer', 'educacao',
        'impostos_taxas', 'transferencias', 'salario_receitas', 'compras',
        'servicos_financeiros', 'outros'
    );

    CREATE TYPE classification_status AS ENUM (
        'pending', 'running', 'completed', 'partial', 'failed'
    );

    -- Uma importação só existe se o arquivo inteiro foi gravado: o upload roda numa
    -- transação só, então não há estado "processando" para acompanhar.
    CREATE TABLE imports (
        id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        original_filename varchar(255),
        total_rows        integer NOT NULL,
        valid_rows        integer NOT NULL,
        invalid_rows      integer NOT NULL,
        created_at        timestamptz NOT NULL DEFAULT now()
    );

    CREATE TABLE transactions (
        id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        import_id     uuid NOT NULL REFERENCES imports (id) ON DELETE CASCADE,
        -- Posição da linha de dados no arquivo (1 = primeira linha após o cabeçalho).
        row_number    integer NOT NULL,
        external_id   varchar(64),
        occurred_on   date NOT NULL,
        description   text NOT NULL,
        amount_cents  bigint NOT NULL,
        -- Nulas até a classificação rodar.
        category      accounting_category,
        needs_review  boolean NOT NULL DEFAULT false
    );
    -- (import_id, id): o UPDATE da classificação percorre uma importação em faixas de id.
    -- Também atende o ON DELETE CASCADE de imports.
    CREATE INDEX transactions_import_id_id_idx ON transactions (import_id, id);

    -- Uma linha por campo inválido: uma linha do CSV com 3 problemas gera 3 registros.
    CREATE TABLE import_errors (
        id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        import_id  uuid NOT NULL REFERENCES imports (id) ON DELETE CASCADE,
        row_number integer NOT NULL,
        field      varchar(32) NOT NULL,
        value      text NOT NULL,
        reason     text NOT NULL
    );
    CREATE INDEX import_errors_import_id_id_idx ON import_errors (import_id, id);

    -- Outbox transacional: o evento é gravado na mesma transação da importação e um
    -- relay o publica no RabbitMQ. Nada se perde entre "gravei" e "publiquei".
    CREATE TABLE outbox_events (
        id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        event_type   varchar(64) NOT NULL,
        payload      jsonb NOT NULL,
        created_at   timestamptz NOT NULL DEFAULT now(),
        published_at timestamptz,
        attempts     integer NOT NULL DEFAULT 0,
        last_error   text
    );
    -- Índice parcial: só os pendentes, que são poucos. É o que o relay consulta.
    CREATE INDEX outbox_events_pending_idx ON outbox_events (id) WHERE published_at IS NULL;

    -- Cache de classificação: cada descrição normalizada vai ao LLM uma vez só.
    -- Um registro de outra versão do prompt conta como ausente e é reclassificado.
    CREATE TABLE description_classifications (
        normalized_description text PRIMARY KEY,
        category               accounting_category NOT NULL,
        confidence             numeric(3, 2) NOT NULL CHECK (confidence BETWEEN 0 AND 1),
        needs_review           boolean NOT NULL,
        prompt_version         varchar(32) NOT NULL,
        model                  varchar(64) NOT NULL,
        classified_at          timestamptz NOT NULL DEFAULT now()
    );

    -- Estado da classificação de cada importação. `partial`: o teto de chamadas ao LLM
    -- foi atingido e parte das descrições ficou sem categoria.
    CREATE TABLE import_classifications (
        import_id             uuid PRIMARY KEY REFERENCES imports (id) ON DELETE CASCADE,
        status                classification_status NOT NULL DEFAULT 'pending',
        distinct_descriptions integer NOT NULL DEFAULT 0,
        cache_hits            integer NOT NULL DEFAULT 0,
        llm_calls             integer NOT NULL DEFAULT 0,
        classified_rows       integer NOT NULL DEFAULT 0,
        needs_review_rows     integer NOT NULL DEFAULT 0,
        prompt_version        varchar(32),
        model                 varchar(64),
        error_message         text,
        attempts              integer NOT NULL DEFAULT 0,
        requested_at          timestamptz NOT NULL DEFAULT now(),
        started_at            timestamptz,
        finished_at           timestamptz
    );

    -- Única definição de normalização do sistema. Fica no banco porque é usada dos dois
    -- lados: no SELECT DISTINCT que monta a lista para o LLM e no UPDATE ... FROM que
    -- aplica o resultado. Se fosse reimplementada em Python, as duas poderiam divergir.
    --
    -- Os acentos saem por translate (maiúsculas e minúsculas), e não por lower(): em
    -- locale C, lower('Á') continua 'Á'. Depois, tudo que não é letra vira espaço:
    -- 'PAG*IFOOD 1234' -> 'pag ifood'.
    CREATE FUNCTION normalize_description(description text) RETURNS text
    LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE
    RETURN btrim(regexp_replace(
        lower(translate(
            description,
            'ÁÀÂÃÄÉÈÊËÍÌÎÏÓÒÔÕÖÚÙÛÜÇÑáàâãäéèêëíìîïóòôõöúùûüçñ',
            'AAAAAEEEEIIIIOOOOOUUUUCNaaaaaeeeeiiiiooooouuuucn'
        )),
        '[^a-z]+', ' ', 'g'
    ));
    """)


def downgrade() -> None:
    op.execute("""
    DROP FUNCTION normalize_description(text);
    DROP TABLE import_classifications;
    DROP TABLE description_classifications;
    DROP TABLE outbox_events;
    DROP TABLE import_errors;
    DROP TABLE transactions;
    DROP TABLE imports;
    DROP TYPE classification_status;
    DROP TYPE accounting_category;
    """)
