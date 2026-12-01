"""Model de custo de ferramentas externas — uma linha por consumo cobrado.

`ai_calls` mede chamada de IA (tokens). Apify e Tavily não cobram token:
cobram resultado e busca. Guardar isso em `ai_calls` contaminaria a
latência e o breakdown por feature do painel; por isso a tabela separada,
que soma na MESMA moeda (US$) na aba de Custos.

Regras:
- `units` é a quantidade cobrada, com `unit_kind` dizendo o que ela é
  (`result` na Apify, `credit` no Tavily) — sem isso o número não audita;
- `cost_usd` vem da nossa tabela (`tool_pricing`), nunca do provedor;
- como `ai_calls`, é append-only e descartável: apagar não afeta o produto.
"""
from datetime import datetime
from decimal import Decimal

from sqlalchemy import DateTime, ForeignKey, Integer, Numeric, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class ExternalCost(Base):
    __tablename__ = "external_costs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    user_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id"), nullable=True, index=True
    )
    request_id: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    # apify | tavily
    provider: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    # Quantidade cobrada (resultados, créditos, chamadas).
    units: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # result | credit — o que `units` significa.
    unit_kind: Mapped[str] = mapped_column(String(20), nullable=False)
    cost_usd: Mapped[Decimal] = mapped_column(
        Numeric(16, 8), nullable=False, default=Decimal("0")
    )
    # Escavação que gerou o gasto (mesmo id dos chunks em `ai_calls`).
    batch_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now(), index=True
    )
