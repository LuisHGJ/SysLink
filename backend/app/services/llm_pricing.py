"""Preços de IA e cálculo de custo por chamada.

Duas fontes, nesta ordem:
1. tabela `llm_prices` (editável sem deploy — fonte da verdade);
2. `DEFAULT_PRICES` aqui, para o sistema funcionar antes de qualquer seed
   e nos testes (sem banco).

Modelo desconhecido devolve `None`: o custo vira 0 **e** sai um warning no
log. Assumir 0 em silêncio é como um painel de custo mente.
"""
from dataclasses import dataclass

from app.logging_config import get_logger

logger = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class Price:
    """US$ por 1 milhão de tokens de entrada/saída."""

    in_per_1m: float
    out_per_1m: float


# Valores de referência (nov/2026). O `:free` da OpenRouter é genuinamente
# US$ 0 — e a tela deve mostrar isso, não esconder a linha.
DEFAULT_PRICES: dict[str, Price] = {
    "nvidia/nemotron-3.5-lightning:free": Price(0.0, 0.0),
    "nvidia/nemotron-3.5-embed-1b:free": Price(0.0, 0.0),
    "text-embedding-3-small": Price(0.02, 0.0),
    "openai/text-embedding-3-small": Price(0.02, 0.0),
    # Assistente conversacional: usa o mesmo `:free` acima (custo 0).
    "openai/gpt-4o-mini": Price(0.15, 0.60),
    "anthropic/claude-3.5-haiku": Price(0.80, 4.00),
}


def default_price(model: str) -> Price | None:
    """Preço default do modelo (match exato, depois pelo último segmento)."""
    if not model:
        return None
    if model in DEFAULT_PRICES:
        return DEFAULT_PRICES[model]
    short = model.rsplit("/", 1)[-1]
    return DEFAULT_PRICES.get(short)


def cost_usd(tokens_in: int, tokens_out: int, price: Price | None) -> float:
    """Custo em dólar dos tokens informados (0 sem preço conhecido)."""
    if price is None:
        return 0.0
    return (
        (max(tokens_in, 0) / 1_000_000) * price.in_per_1m
        + (max(tokens_out, 0) / 1_000_000) * price.out_per_1m
    )


def extract_usage(payload: dict) -> tuple[int, int]:
    """(tokens_in, tokens_out) do corpo de resposta OpenAI-compatible.

    `usage` pode vir ausente (provedor diferente, resposta parcial): nesse
    caso conta 0 em vez de estourar a chamada que já deu certo.
    """
    usage = payload.get("usage") or {}
    tokens_in = usage.get("prompt_tokens") or usage.get("input_tokens") or 0
    tokens_out = usage.get("completion_tokens") or usage.get("output_tokens") or 0
    try:
        return int(tokens_in), int(tokens_out)
    except (TypeError, ValueError):  # pragma: no cover — payload exótico
        return 0, 0
