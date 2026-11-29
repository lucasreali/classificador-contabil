# Resultado da avaliação

Gerado por `eval/run_eval.py` com o Gemini de verdade. Não edite à mão.

| | |
|---|---|
| Data (UTC) | 2026-11-29 14:02 |
| Modelo | `gemini-3.5-flash-lite` |
| Versão do prompt | `v1-c5b8984d` |
| Lançamentos | 200 ([`rotulados.csv`](rotulados.csv)) |
| Chamadas ao LLM | 2 (lotes de 100) |
| Confiança mínima | 0.6 |

## Resumo

| Métrica | Valor |
|---|---:|
| **Acurácia geral** | **95.5%** (191/200) |
| Enviados para revisão | 4.0% |
| Acurácia do que é aplicado sem revisão | 95.8% (184/192) |
| Limite do CI ([`limite.toml`](limite.toml)) | 80.0%: acima |

Um lançamento enviado para revisão conta como erro na acurácia geral, a menos que o gabarito seja `outros`.

## Por categoria

| Categoria | Lançamentos | Acertos | Acurácia |
|---|---:|---:|---:|
| Alimentação | 20 | 20 | 100.0% |
| Transporte | 18 | 18 | 100.0% |
| Moradia | 16 | 15 | 93.8% |
| Saúde | 16 | 16 | 100.0% |
| Lazer | 18 | 18 | 100.0% |
| Educação | 12 | 10 | 83.3% |
| Impostos e taxas | 16 | 16 | 100.0% |
| Transferências | 18 | 17 | 94.4% |
| Salário e receitas | 16 | 16 | 100.0% |
| Compras | 18 | 18 | 100.0% |
| Serviços financeiros | 20 | 20 | 100.0% |
| Outros | 12 | 7 | 58.3% |

## Matriz de confusão

Linhas: categoria do gabarito. Colunas: categoria prevista.

| | ali | tra | mor | sau | laz | edu | imp | tsf | sal | com | fin | out |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **ali** | 20 | · | · | · | · | · | · | · | · | · | · | · |
| **tra** | · | 18 | · | · | · | · | · | · | · | · | · | · |
| **mor** | · | · | 15 | · | · | · | · | · | · | 1 | · | · |
| **sau** | · | · | · | 16 | · | · | · | · | · | · | · | · |
| **laz** | · | · | · | · | 18 | · | · | · | · | · | · | · |
| **edu** | · | · | · | · | · | 10 | · | · | · | 2 | · | · |
| **imp** | · | · | · | · | · | · | 16 | · | · | · | · | · |
| **tsf** | · | · | · | · | · | · | · | 17 | · | · | · | 1 |
| **sal** | · | · | · | · | · | · | · | · | 16 | · | · | · |
| **com** | · | · | · | · | · | · | · | · | · | 18 | · | · |
| **fin** | · | · | · | · | · | · | · | · | · | · | 20 | · |
| **out** | · | · | · | · | · | · | · | · | · | 2 | 3 | 7 |

Legenda: `ali` Alimentação, `tra` Transporte, `mor` Moradia, `sau` Saúde, `laz` Lazer, `edu` Educação, `imp` Impostos e taxas, `tsf` Transferências, `sal` Salário e receitas, `com` Compras, `fin` Serviços financeiros, `out` Outros.

## Erros

| Descrição | Gabarito | Previsto | Confiança | Revisão |
|---|---|---|---:|:-:|
| `LIVRARIA CULTURA` | Educação | Compras | 0.95 |  |
| `PAPELARIA KALUNGA` | Educação | Compras | 0.95 |  |
| `LEROY MERLIN` | Moradia | Compras | 1.00 |  |
| `APPLE.COM/BILL` | Outros | Compras | 0.90 |  |
| `PAYPAL *PAYPAL` | Outros | Compras | 0.70 |  |
| `PICPAY*PAGAMENTO` | Outros | Serviços financeiros | 0.70 |  |
| `SAQUE BANCO 24 HORAS` | Outros | Serviços financeiros | 0.80 |  |
| `SAQUE TERMINAL ATM` | Outros | Serviços financeiros | 0.80 |  |
| `PIX RECEBIDO DEVOLUCAO` | Transferências | Outros | 0.60 | sim |
