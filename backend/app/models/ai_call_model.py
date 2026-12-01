"""Model de telemetria de IA — uma linha por chamada de LLM.

Fonte da verdade do painel `/llmops`: é daqui que saem custo, latência,
tokens, taxa de erro e bloqueio de guardrail, **sempre escopados por
`user_id`**. Nenhuma ferramenta externa sabe a qual usuário a chamada
pertence; por isso a tabela é local e append-only.

Regras:
- `cost_usd` é calculado no nosso código (`llm_pricing`) a partir de
  `tokens_in`/`tokens_out` — nunca copiado do provedor;
- `prompt_preview`/`response_preview` são NULL por padrão
  (`LLMOPS_STORE_PROMPTS=false`): guardar prompt é dobrar a PII no banco;
- apagar a linha não afeta nada do produto: telemetria é descartável.
"""
from datetime import datetime
from decimal import Decimal

from sqlalchemy import DateTime, ForeignKey, Integer, Numeric, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class AiCall(Base):
    __tablename__ = "ai_calls"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    # Usuário dono da chamada. NULL só para jobs de sistema que não têm
    # usuário (ex.: backfill global), nunca para chamada de request.
    user_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id"), nullable=True, index=True
    )
    # Mesmo id do header `x-request-id` e do `instance` do problem+json:
    # é o que liga "deu erro na tela" ao log e à chamada de IA.
    request_id: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    # copiloto | classificacao | embedding | excavate
    feature: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    provider: Mapped[str] = mapped_column(String(30), nullable=False, default="openrouter")
    model: Mapped[str] = mapped_column(String(120), nullable=False)
    # Hash do prompt de sistema em uso — liga queda de qualidade a mudança
    # de prompt ("o que mudou naquela semana?").
    prompt_version: Mapped[str | None] = mapped_column(String(12), nullable=True)
    # ok | error | timeout | guardrail_blocked | format_retry | prose_fallback
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="ok", index=True)
    http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    latency_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tokens_in: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tokens_out: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # numeric(16,8): 8 casas são necessárias para custo de embedding
    # (7 tokens × US$0,02/1M = 0,00000014) — com 6 casas toda chamada
    # pequena arredondaria para zero e o painel mentiria.
    cost_usd: Mapped[Decimal] = mapped_column(
        Numeric(16, 8), nullable=False, default=Decimal("0")
    )
    # price_violation | schema_invalid | pii_leak | ...
    guardrail: Mapped[str | None] = mapped_column(String(30), nullable=True)
    # Contexto do produto: qual lead gerou a chamada e qual lote de
    # classificação (os chunks de uma escavação compartilham o batch).
    lead_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    batch_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    error_code: Mapped[str | None] = mapped_column(String(40), nullable=True)
    prompt_preview: Mapped[str | None] = mapped_column(Text, nullable=True)
    response_preview: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now(), index=True
    )
