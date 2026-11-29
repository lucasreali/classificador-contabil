# Classificador contábil

[![CI](https://github.com/lucasreali/classificador-contabil/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/lucasreali/classificador-contabil/actions/workflows/ci.yml)
![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)
![PostgreSQL 18](https://img.shields.io/badge/PostgreSQL-18-4169E1?logo=postgresql&logoColor=white)
![RabbitMQ 4](https://img.shields.io/badge/RabbitMQ-4-FF6600?logo=rabbitmq&logoColor=white)
![mypy strict](https://img.shields.io/badge/mypy-strict-2A6DB2)

Serviço que importa **extratos bancários** em CSV e classifica cada lançamento numa
**categoria contábil** (alimentação, impostos e taxas, transferências, salário e receitas...)
usando um **LLM com saída estruturada** (Gemini), com a resposta validada por **Pydantic**
e gravada no **PostgreSQL**.

O foco é o que separa um protótipo de um sistema que dá para operar: o modelo nunca inventa
categoria, o custo por importação tem teto, falhas do provedor não perdem trabalho, e a
qualidade é **medida** contra um conjunto rotulado à mão, com limite no CI.

---

## Sumário

- [O que este projeto demonstra](#o-que-este-projeto-demonstra)
- [Como rodar](#como-rodar)
- [Arquitetura](#arquitetura)
- [Classificação com LLM](#classificação-com-llm)
- [Custo e cota](#custo-e-cota)
- [Aplicando o resultado a milhões de linhas](#aplicando-o-resultado-a-milhões-de-linhas)
- [Resiliência](#resiliência)
- [Avaliação](#avaliação)
- [Modelo de dados](#modelo-de-dados)
- [API HTTP](#api-http)
- [Testes e CI](#testes-e-ci)
- [Decisões técnicas](#decisões-técnicas)
- [Limitações conhecidas](#limitações-conhecidas)
- [Roadmap](#roadmap)

---

## O que este projeto demonstra

| Tema | Onde está |
|---|---|
| Python, FastAPI e REST | `api` (upload em stream, consulta, reclassificação) e `worker` (health, métricas), dois processos |
| LLM com saída estruturada | `response_schema` gerado de um model Pydantic com enum fechado; resposta revalidada item a item ([detalhes](#classificação-com-llm)) |
| Automação contábil | Plano de 12 categorias com critérios escritos, uso do sinal (débito/crédito), revisão humana para o que é incerto |
| Classificação de transações | Normalização no banco, cache por descrição, lotes, teto de chamadas, `UPDATE ... FROM` em lotes |
| Validação de IA com critérios de aceitação | 200 lançamentos rotulados, acurácia, matriz de confusão e limite mínimo no CI ([avaliação](#avaliação)) |
| Mensageria e integração entre sistemas | Outbox transacional, RabbitMQ com ack manual, retry por TTL e DLQ |
| PostgreSQL e SQL | `COPY FROM STDIN`, `FOR UPDATE SKIP LOCKED`, função SQL `IMMUTABLE`, índice parcial, upsert |
| Engenharia | Portas e adapters, Ruff, mypy strict, pytest, Testcontainers, Docker multi-stage, GitHub Actions |

---

## Como rodar

Requisitos: Docker. Para desenvolver fora do Docker: Python 3.12+ e [uv](https://docs.astral.sh/uv/).

```bash
# Sem chave: tudo sobe; a api importa e o worker fica em modo degradado (não classifica)
docker compose up --build

# Com chave (https://aistudio.google.com/apikey): o worker classifica
GEMINI_API_KEY=... docker compose up --build
```

Sobe PostgreSQL, RabbitMQ, aplica as migrações e inicia a `api` (porta 8000) e o `worker`
(porta 8001). Painel do RabbitMQ: <http://localhost:15673> (usuário e senha `classificador`).

```bash
# Importa um extrato (corpo bruto text/csv)
curl --data-binary @extrato.csv -H 'Content-Type: text/csv' \
  'http://localhost:8000/imports?filename=extrato.csv'

# Acompanha a classificação
curl http://localhost:8000/imports/<id>

# Pede uma nova classificação, ignorando o cache
curl -X POST 'http://localhost:8000/imports/<id>/reclassify?ignore_cache=true'

# Métricas do worker (Prometheus)
curl http://localhost:8001/metrics
```

### Formato do CSV

```csv
date;description;amount
01/03/2024;PAG*IFOOD SAO PAULO;-45,90
2024-03-02,UBER *TRIP,-22.10
```

| Coluna | Regra |
|---|---|
| `date` | `YYYY-MM-DD` ou `DD/MM/AAAA`, data real (rejeita 30/02) |
| `description` | obrigatória, até 500 caracteres |
| `amount` | `-1234.56` ou `-1.234,56`; negativo é débito |
| `external_id` | opcional, até 64 caracteres |

Separador `,` ou `;` (decidido pelo cabeçalho), colunas em qualquer ordem, BOM aceito.
Linhas inválidas não derrubam a importação: são contadas e detalhadas em `/imports/<id>/errors`.

### Desenvolvimento

| Comando | O que faz |
|---|---|
| `uv run pytest` | Testes unitários e de integração (Testcontainers; precisa Docker) |
| `uv run pytest -m "not integration"` | Só os unitários, sem Docker e sem chave |
| `uv run ruff check && uv run ruff format --check` | Lint e formatação |
| `uv run mypy` | Tipos (strict) |
| `GEMINI_API_KEY=... uv run python eval/run_eval.py` | Avaliação com o Gemini de verdade |

---

## Arquitetura

```mermaid
flowchart LR
    client([Cliente])

    subgraph api["api (FastAPI)"]
        upload["POST /imports<br/>CSV em stream"]
        reclass["POST /imports/:id/reclassify"]
        relay["relay do outbox"]
    end

    subgraph worker["worker (FastAPI + aio-pika)"]
        consumer["consumer<br/>ack manual"]
        service["ClassificationService<br/>cache, lotes, teto"]
    end

    pg[("PostgreSQL<br/>transactions, outbox_events,<br/>description_classifications")]
    mq{{"RabbitMQ<br/>classifications, retry, dlq"}}
    llm["Gemini<br/>response_schema"]

    client -->|CSV| upload
    client --> reclass
    upload -->|"COPY + evento no outbox<br/>(uma transação)"| pg
    reclass -->|evento no outbox| pg
    relay -->|lê pendentes| pg
    relay -->|publica com confirm| mq
    mq --> consumer --> service
    service -->|"DISTINCT, cache,<br/>UPDATE ... FROM"| pg
    service -->|"só o que falta no cache,<br/>em lotes"| llm
    consumer -->|retry ou DLQ| mq
```

```mermaid
sequenceDiagram
    autonumber
    actor C as Cliente
    participant A as api
    participant P as PostgreSQL
    participant Q as RabbitMQ
    participant W as worker
    participant G as Gemini

    C->>A: POST /imports (text/csv)
    A->>P: BEGIN, COPY transactions, INSERT outbox import.completed, COMMIT
    A-->>C: 201 { status: pending }
    A->>Q: relay publica (publisher confirm)
    Q->>W: entrega (prefetch 1)
    W->>P: SELECT DISTINCT normalize_description(...) que falta no cache
    loop um lote de até 100 descrições por chamada, até o teto
        W->>G: classifica o lote (response_schema)
        G-->>W: JSON
        W->>W: Pydantic item a item, regras de confiança
        W->>P: upsert no cache (é também o checkpoint)
    end
    W->>P: UPDATE transactions ... FROM cache, em faixas de id
    W->>Q: ack
```

**Por que dois processos?** O upload precisa responder rápido; a classificação depende de
um serviço externo lento, com cota, que pode cair. Separados, o upload nunca espera o LLM,
e o worker escala (ou para, sem chave) sem afetar a api.

---

## Classificação com LLM

### Por que um LLM, e não regras ou um modelo treinado

- **Regras por palavra-chave** acertam o óbvio (`UBER`, `NETFLIX`) e quebram na cauda longa:
  milhares de estabelecimentos, abreviações de adquirente (`PAG*`, `MP*`, `IFD*`), nomes de
  pessoas em PIX. Manter a lista é trabalho sem fim.
- **Um classificador treinado** precisaria de milhares de exemplos rotulados por categoria,
  que não existem no começo de um produto.
- **Um LLM** já conhece estabelecimentos brasileiros e entende contexto ("crédito de
  `SALARIO ACME`" é receita, "débito de `PIX ENVIADO JOAO`" é transferência). O risco dele
  é responder qualquer coisa. O resto do desenho existe para controlar esse risco.

### O contrato com o modelo

1. **Enum fechado em três lugares.** `AccountingCategory` no Python, o `response_schema`
   enviado ao Gemini (gerado do model Pydantic, com `enum`) e o tipo `accounting_category`
   no banco. Um teste garante que o enum do Python é idêntico ao da migração.
2. **A resposta passa de novo pelo Pydantic, item a item.** O schema orienta o modelo, mas
   quem garante o contrato é a validação deste lado. Um item inválido é descartado sem
   perder os bons do mesmo lote; JSON quebrado não derruba nada.
3. **Regras sobre o que sobrou** ([`rules.py`](src/classificador/classification/rules.py)):

| Situação | Resultado |
|---|---|
| Categoria do enum, confiança ≥ `MIN_CONFIDENCE` (0,6) | categoria aplicada |
| Confiança abaixo do mínimo | `outros` + revisão (a confiança fica guardada) |
| Categoria fora do enum, confiança fora de [0, 1], item ausente | `outros` + revisão |
| `outros` com confiança alta | `outros` + revisão: não diz nada sobre o lançamento |
| Índice fora do lote ou repetido | descartado |
| Descrição sem letras (`123456`) | `outros` + revisão, sem chamar o modelo |

O prompt ([`gemini.py`](src/classificador/classification/gemini.py)) traz o critério de cada
categoria, o ruído típico de extrato e o **sinal** do lançamento. Os mesmos critérios
([`categories.py`](src/classificador/domain/categories.py)) guiaram a rotulagem do conjunto
de avaliação: modelo e gabarito seguem a mesma regra.

A **versão do prompt** é o hash do texto e do schema. Mudou o prompt, mudou a versão, e o
cache classificado com o prompt antigo é refeito. Não depende de alguém lembrar de incrementar.

---

## Custo e cota

A cota gratuita do Gemini é pequena e muda sem aviso. Cada camada reduz chamadas:

```mermaid
flowchart TD
    rows["importação com N transações"] --> norm["normalize_description() no banco<br/>'PAG*IFOOD 1234' e 'pag*ifood 9876' -> 'pag ifood'"]
    norm --> distinct["SELECT DISTINCT: só descrições distintas"]
    distinct --> cache{"no cache com a<br/>versão atual do prompt?"}
    cache -->|sim| apply["aplica"]
    cache -->|não| batch["lotes de até 100 por chamada"]
    batch --> limit["limitador de RPM + backoff no 429<br/>(respeita o retryDelay do servidor)"]
    limit --> cap{"teto de chamadas<br/>da importação?"}
    cap -->|dentro| llm["Gemini"] --> save["grava no cache"] --> apply
    cap -->|atingido| partial["status partial:<br/>o resto fica sem categoria"]
```

- **Normalização no banco, numa função `IMMUTABLE`.** É a única definição do sistema e é
  usada dos dois lados: no `DISTINCT` que monta a lista para o LLM e no `UPDATE ... FROM` que
  aplica o resultado. Reimplementada em Python, as duas poderiam divergir.
- **Cache compartilhado entre importações.** O segundo extrato do mesmo cliente quase não
  chama o modelo.
- **O cache também é o checkpoint.** Cada lote vai para o cache assim que volta. Se o
  provedor cair no meio, a retentativa não paga de novo o que já foi classificado; o teto
  (`MAX_LLM_CALLS_PER_IMPORT`) soma as tentativas do mesmo pedido.
- **Rate limit do lado do cliente** (`GEMINI_REQUESTS_PER_MINUTE`): espaçar as chamadas sai
  mais barato que tomar 429 e esperar o backoff. O retry interno do SDK fica desligado, para
  haver um retry só, com jitter.

---

## Aplicando o resultado a milhões de linhas

```sql
UPDATE transactions t
   SET category = c.category, needs_review = c.needs_review
  FROM description_classifications c
 WHERE t.import_id = $1
   AND t.id >= $2 AND t.id < $3                          -- uma faixa por transação
   AND c.normalized_description = normalize_description(t.description)
   AND (t.category IS DISTINCT FROM c.category OR t.needs_review <> c.needs_review)
```

- **Nenhuma linha vem para o Python.** O banco junta transações e cache.
- **Faixas de id** (`APPLY_BATCH_ROWS`, 50.000), cada uma na sua transação: sem lock longo
  na tabela. O índice `(import_id, id)` atende exatamente esse acesso.
- **`IS DISTINCT FROM` evita reescrever o que já está certo.** No Postgres todo `UPDATE` cria
  uma versão nova da linha (MVCC); reaplicar sem o filtro geraria bloat à toa. Um teste de
  integração confere que o `xmin` das linhas não muda ao reaplicar.

---

## Resiliência

| Cenário | Comportamento |
|---|---|
| RabbitMQ fora durante o upload | Upload responde 201; o evento espera no outbox e sai quando o broker voltar |
| Gemini responde 429 ou 5xx | Backoff exponencial com jitter na própria chamada, respeitando o `retryDelay` |
| Gemini fora por minutos | A mensagem vai para `classifications.retry.{5s,30s,2m}` (TTL) e volta; o cache evita repetir trabalho |
| Gemini fora por mais tempo | Tentativas esgotadas: status `failed`, mensagem em `classifications.dlq` |
| Chave inválida ou modelo inexistente | Não repete: `failed` e DLQ, para reprocessar depois de corrigir |
| Worker cai no meio | Sem ack, o RabbitMQ reentrega; o cache já tem os lotes prontos |
| Mesmo evento entregue duas vezes | Inofensivo: cache e `UPDATE` são idempotentes |
| Sem `GEMINI_API_KEY` | Worker sobe, avisa no log e **não consome**: os pedidos esperam na fila, sem se perder |
| Duas réplicas da api publicando o outbox | `FOR UPDATE SKIP LOCKED`: cada evento sai uma vez |

O padrão de entrega é o mesmo em todo lugar: **publicar (e esperar o publisher confirm) antes
do ack**. Se o processo cair entre os dois, a mensagem duplica, o que é inofensivo; na ordem
inversa, ela se perderia.

---

## Avaliação

[`eval/rotulados.csv`](eval/rotulados.csv) tem **200 lançamentos** de extrato brasileiro
rotulados à mão: ruído de adquirente (`PAG*IFOOD`, `MP*MERCADOLIVRE`, `IFD*IFOOD SAO PAULO BR`),
números de cartão e parcela, descrições genéricas (`PAGAMENTO BOLETO`, `SAQUE BANCO 24 HORAS`)
e casos ambíguos de propósito (`BRADESCO SAUDE`, `LEROY MERLIN`, `BAR DO ZE`).

[`eval/run_eval.py`](eval/run_eval.py) roda o **mesmo adapter, prompt e regras de produção**
contra o Gemini de verdade e grava [`eval/resultado.md`](eval/resultado.md) com acurácia geral,
acurácia por categoria, matriz de confusão e cada erro. No CI, um job separado roda a
avaliação a cada push para `main` e **falha se a acurácia cair abaixo de
[`eval/limite.toml`](eval/limite.toml)**.

### Última avaliação

`gemini-3.5-flash-lite`, prompt `v1-c5b8984d`, 2 chamadas (lotes de 100), em 2026-11-29.
Relatório completo, com a matriz de confusão: [`eval/resultado.md`](eval/resultado.md).

| Métrica | Valor |
|---|---:|
| **Acurácia geral** | **95,5%** (191/200) |
| Enviados para revisão | 4,0% (8/200) |
| Acurácia do que é aplicado sem revisão | 95,8% (184/192) |
| Limite no CI | 90% |

| Categoria | Acurácia | | Categoria | Acurácia |
|---|---:|---|---|---:|
| Alimentação | 20/20 | | Impostos e taxas | 16/16 |
| Transporte | 18/18 | | Transferências | 17/18 |
| Moradia | 15/16 | | Salário e receitas | 16/16 |
| Saúde | 16/16 | | Compras | 18/18 |
| Lazer | 18/18 | | Serviços financeiros | 20/20 |
| Educação | 10/12 | | Outros | 7/12 |

**O que os 9 erros mostram:**

- **Fronteira entre categorias, não estabelecimento desconhecido.** `LIVRARIA CULTURA` e
  `PAPELARIA KALUNGA` (gabarito: educação) e `LEROY MERLIN` (gabarito: moradia) foram para
  compras, com confiança alta. O modelo reconheceu as lojas; a discordância é sobre o
  critério. São casos que um plano de contas da empresa resolveria com uma regra explícita.
- **O modelo evita `outros`.** 5 dos 12 lançamentos genéricos (`SAQUE BANCO 24 HORAS`,
  `PAYPAL *PAYPAL`, `APPLE.COM/BILL`) receberam uma categoria concreta, com confiança entre
  0,7 e 0,9, que fica acima do mínimo e escapa da revisão. É o erro mais caro do conjunto,
  porque entra nos lançamentos sem ninguém olhar.
- **A confiança do modelo não basta como filtro.** Os erros têm confiança média de 0,82, e
  6 dos 9 estão em 0,8 ou mais: o mínimo de 0,6 não os pega. Medir quanto um mínimo maior
  custaria em acertos enviados à revisão é o próximo passo da avaliação.

O número vem de uma execução: o modelo não é determinístico, e o limite do CI tem margem
para essa oscilação. O job de avaliação roda a cada push para `main` e publica o relatório
como artefato.

Um lançamento enviado para revisão conta como erro na acurácia geral (a menos que o gabarito
seja `outros`), então o número é conservador. O relatório mostra também a acurácia do que é
aplicado **sem** revisão, que é o que de fato entra nos lançamentos sem ninguém olhar.

---

## Modelo de dados

```mermaid
erDiagram
    imports ||--o{ transactions : tem
    imports ||--o{ import_errors : tem
    imports ||--|| import_classifications : "estado da classificação"
    transactions }o--o| description_classifications : "normalize_description(description)"

    transactions {
        bigint id PK
        uuid import_id FK
        int row_number
        date occurred_on
        text description
        bigint amount_cents
        enum category "nula até classificar"
        bool needs_review
    }
    description_classifications {
        text normalized_description PK
        enum category
        numeric confidence
        bool needs_review
        varchar prompt_version
        varchar model
        timestamptz classified_at
    }
    import_classifications {
        uuid import_id PK
        enum status "pending, running, completed, partial, failed"
        int distinct_descriptions
        int cache_hits
        int llm_calls
        int classified_rows
        int needs_review_rows
        text error_message
        timestamptz requested_at
    }
    outbox_events {
        bigint id PK
        varchar event_type
        jsonb payload
        timestamptz published_at "índice parcial: pendentes"
        int attempts
        text last_error
    }
```

Migrações em SQL explícito com Alembic ([`0001_schema_inicial.py`](src/classificador/db/migrations/versions/0001_schema_inicial.py)).
Dinheiro em centavos `bigint`; a conversão de `-1.234,56` para `-123456` não passa por `float`.

---

## API HTTP

| Rota | Descrição |
|---|---|
| `POST /imports?filename=` | CSV como corpo `text/csv`. `201` com contadores; `400` vazio, `413` acima de `MAX_UPLOAD_BYTES`, `415` tipo errado, `422` cabeçalho, aspas ou codificação |
| `GET /imports/{id}` | Contadores e estado da classificação (status, chamadas ao LLM, cache, revisão) |
| `GET /imports/{id}/errors` | Erros por campo (os primeiros `MAX_STORED_ERRORS`; a contagem é sempre exata) |
| `POST /imports/{id}/reclassify?ignore_cache=` | `202`; nova classificação pelo outbox |
| `GET /health` (api e worker) | `503` se o Postgres não responde; o worker diz se está classificando |
| `GET /metrics` (worker) | Prometheus: mensagens por desfecho, chamadas e latência do LLM, descrições por origem, transações para revisão |

---

## Testes e CI

| Nível | O que garante |
|---|---|
| Unitário (sem Docker, sem chave) | Validação de linha, regras sobre a resposta do LLM, serviço com **LLM falso** (cache, lotes, teto, retentativa, reclassificação), adapter do Gemini com **respostas gravadas** (429 com `retryDelay`, 5xx, JSON quebrado), handler de mensagens (retry, DLQ, nack) |
| Integração (Testcontainers) | Migrações e `normalize_description`, `COPY` com rollback no meio do arquivo, `SKIP LOCKED` com duas réplicas, `UPDATE ... FROM` sem reescrever linhas |
| Ponta a ponta | api e worker de verdade com Postgres e RabbitMQ reais: upload classificado, LLM fora passando pelas filas de retry até a DLQ, worker sem chave deixando a mensagem na fila |

**GitHub Actions** ([`ci.yml`](.github/workflows/ci.yml)): Ruff, mypy strict e pytest em
Python 3.12 e 3.14; build da imagem e subida da stack **sem a chave**, conferindo os dois
`/health`; e o job de avaliação com o Gemini de verdade, só em push para `main`.

---

## Decisões técnicas

| Decisão | Alternativas | Por quê |
|---|---|---|
| LLM com `response_schema` + Pydantic | regras por palavra-chave, classificador treinado | Cobre a cauda longa sem dados rotulados; o schema e a validação contêm o risco de resposta livre |
| Enum fechado no Python, no schema e no banco | texto livre | Categoria inventada é impossível de gravar, mesmo com bug no código |
| Validar item a item | validar a resposta inteira | Um item ruim não descarta o lote todo nem gasta outra chamada |
| Normalização numa função SQL `IMMUTABLE` | normalizar em Python | Uma definição só para o `DISTINCT` e o `UPDATE`; o `DISTINCT` roda no banco |
| Cache por descrição normalizada | classificar cada transação | Uma chamada por descrição distinta, reaproveitada entre importações |
| Cache como checkpoint | estado de progresso separado | Retentativa não paga duas vezes, sem tabela extra |
| Versão do prompt pelo hash do texto | número manual | Mudou o prompt, o cache antigo é refeito; ninguém precisa lembrar |
| `UPDATE ... FROM` em faixas de id com `IS DISTINCT FROM` | trazer as linhas para o Python, um `UPDATE` só | Nada sai do banco, sem lock longo, sem reescrever o que já está certo |
| Outbox transacional | publicar direto no upload | Upload funciona com o broker fora; nada se perde entre gravar e publicar |
| Retry por filas com TTL | `sleep` no worker, plugin de delay | Recurso nativo; o worker não fica parado esperando; sem head-of-line blocking |
| Sem chave: não consumir | consumir e descartar | Nada se perde; configurada a chave, a fila é processada |
| Upload numa transação só | lotes com checkpoint | Uma importação existe inteira ou não existe; o teto de tamanho limita a transação |
| Alembic com SQL explícito | autogenerate do SQLAlchemy | O schema usa enum, função SQL e índice parcial; SQL escrito é mais claro que ORM aqui |
| psycopg 3 assíncrono, sem ORM | SQLAlchemy ORM | `COPY`, `SKIP LOCKED` e `UPDATE ... FROM` são SQL; o ORM só atrapalharia |

---

## Limitações conhecidas

- **Não faz conciliação bancária.** Classificar não é conciliar: casar cada lançamento do
  extrato com um documento (nota, boleto, fatura) é o próximo passo natural ([roadmap](#roadmap)).
- **O gabarito tem um rotulador só.** Alguns casos são ambíguos de verdade (`LEROY MERLIN`
  é moradia ou compras?). Um conjunto maior, com dois rotuladores e concordância medida,
  daria um número mais confiável.
- **Sem tela de revisão.** As transações com `needs_review` ficam marcadas, mas ainda não há
  endpoint para um humano corrigir a categoria e alimentar o cache com a correção.
- **Reclassificação sem trava.** Dois pedidos seguidos para a mesma importação geram duas
  execuções; o resultado é o mesmo (idempotente), mas a segunda gasta cota.
- **Parse do CSV no event loop.** A leitura cede o controle a cada 1.000 linhas, mas um upload
  muito grande ainda disputa CPU com as outras requisições da api.
- **Upload limitado a `MAX_UPLOAD_BYTES` (100 MB).** É o preço da transação única.

---

## Roadmap

| Fase | Entrega | Status |
|---|---|---|
| 1 | Importação em stream com `COPY`, validação e relatório de erros | Concluída |
| 2 | Outbox transacional, RabbitMQ com retry por TTL e DLQ | Concluída |
| 3 | Classificação com Gemini e Pydantic, cache, lotes, teto e `UPDATE ... FROM` em lotes | Concluída |
| 4 | Avaliação com 200 lançamentos rotulados e limite de acurácia no CI | Concluída: 95,5% |
| 5 | Revisão humana: corrigir categoria pela API e usar as correções como exemplos no prompt | Planejada |
| 6 | Conciliação bancária: casar lançamentos com documentos (notas, boletos, faturas) | Planejada |
