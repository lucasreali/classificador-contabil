"""Plano de categorias contábeis: lista fechada, espelhada no enum `accounting_category`."""

from enum import StrEnum


class AccountingCategory(StrEnum):
    ALIMENTACAO = "alimentacao"
    TRANSPORTE = "transporte"
    MORADIA = "moradia"
    SAUDE = "saude"
    LAZER = "lazer"
    EDUCACAO = "educacao"
    IMPOSTOS_TAXAS = "impostos_taxas"
    TRANSFERENCIAS = "transferencias"
    SALARIO_RECEITAS = "salario_receitas"
    COMPRAS = "compras"
    SERVICOS_FINANCEIROS = "servicos_financeiros"
    OUTROS = "outros"


LABELS: dict[AccountingCategory, str] = {
    AccountingCategory.ALIMENTACAO: "Alimentação",
    AccountingCategory.TRANSPORTE: "Transporte",
    AccountingCategory.MORADIA: "Moradia",
    AccountingCategory.SAUDE: "Saúde",
    AccountingCategory.LAZER: "Lazer",
    AccountingCategory.EDUCACAO: "Educação",
    AccountingCategory.IMPOSTOS_TAXAS: "Impostos e taxas",
    AccountingCategory.TRANSFERENCIAS: "Transferências",
    AccountingCategory.SALARIO_RECEITAS: "Salário e receitas",
    AccountingCategory.COMPRAS: "Compras",
    AccountingCategory.SERVICOS_FINANCEIROS: "Serviços financeiros",
    AccountingCategory.OUTROS: "Outros",
}

# Critério de cada categoria. Vai no prompt e é a referência de quem rotula o conjunto
# de avaliação: modelo e gabarito seguem a mesma regra.
CRITERIA: dict[AccountingCategory, str] = {
    AccountingCategory.ALIMENTACAO: (
        "supermercado, padaria, restaurante, lanchonete, delivery de comida (iFood, Rappi)"
    ),
    AccountingCategory.TRANSPORTE: (
        "combustível, aplicativo de corrida, ônibus, metrô, pedágio, estacionamento, passagem aérea"
    ),
    AccountingCategory.MORADIA: (
        "aluguel, condomínio, energia, água, gás, internet e TV residencial, manutenção da casa"
    ),
    AccountingCategory.SAUDE: "farmácia, plano de saúde, consulta, exame, hospital, dentista",
    AccountingCategory.LAZER: (
        "streaming, cinema, show, jogos, academia, viagem a passeio, hotel, bares"
    ),
    AccountingCategory.EDUCACAO: "mensalidade escolar ou de faculdade, curso, livros, material",
    AccountingCategory.IMPOSTOS_TAXAS: (
        "IPTU, IPVA, IOF, imposto de renda, DARF, DAS, multas, taxas e licenciamento"
    ),
    AccountingCategory.TRANSFERENCIAS: (
        "PIX, TED ou DOC entre pessoas ou contas, sem natureza de receita ou despesa clara"
    ),
    AccountingCategory.SALARIO_RECEITAS: (
        "salário, pró-labore, rendimentos, reembolsos e outros créditos de receita"
    ),
    AccountingCategory.COMPRAS: (
        "varejo e e-commerce em geral: roupas, eletrônicos, marketplace, loja de departamento"
    ),
    AccountingCategory.SERVICOS_FINANCEIROS: (
        "tarifas bancárias, anuidade de cartão, juros, seguros, pagamento de fatura, "
        "investimentos e resgates"
    ),
    AccountingCategory.OUTROS: "nada acima se aplica com segurança",
}
