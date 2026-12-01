"""Preços das ferramentas não-LLM (Apify, Tavily) para a aba de Custos.

O painel de custo não pode esconder gasto que existe: a escavação paga
por resultado na Apify e por busca no Tavily, e esse dinheiro sai da mesma
conta que a IA. Aqui ficam os preços de referência (nov/2026), no mesmo
espírito de `llm_pricing`: número em código auditável, arredondado à
precisão da coluna (`numeric(16,8)`).

São preços de TABELA, não do consumo exato do plano contratado: a Apify
cobra por resultado entregue no plano pago (o free tier é crédito
mensal). Por isso a tela mostra as unidades junto do valor — dá para
recalcular se o plano mudar.
"""
from decimal import Decimal

# Apify: ~US$ 2,70 por 1.000 resultados no actor de busca do Instagram.
APIFY_USD_PER_RESULT = 2.70 / 1000

# Tavily: 1 crédito por busca `basic`; US$ 0,008 por crédito no
# pay-as-you-go (o free tier dá 1.000 créditos/mês).
TAVILY_USD_PER_CREDIT = 0.008
TAVILY_CREDITS_PER_SEARCH = 1


def apify_cost(results: int) -> Decimal:
    """Custo de `results` perfis entregues pela Apify."""
    return Decimal(str(round(max(results, 0) * APIFY_USD_PER_RESULT, 8)))


def tavily_cost(credits: int = TAVILY_CREDITS_PER_SEARCH) -> Decimal:
    """Custo de `credits` buscas no Tavily."""
    return Decimal(str(round(max(credits, 0) * TAVILY_USD_PER_CREDIT, 8)))
