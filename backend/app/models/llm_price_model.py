"""Model da tabela de preços de IA — custo por 1M de tokens.

O custo de cada chamada é calculado localmente a partir desta tabela (com
fallback nos defaults de `llm_pricing`). Preço em tabela auditável é
melhor que preço \"reportado\" pelo provedor: dá para responder por que uma
chamada custou o que custou, e corrigir sem deploy.

Custo de quem NÃO cobra token (Apify por resultado, Tavily por crédito)
não fica aqui: vai para `external_costs`, com a unidade cobrada.
"""
from datetime import datetime

from sqlalchemy import DateTime, Integer, Numeric, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class LlmPrice(Base):
    __tablename__ = "llm_prices"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    provider: Mapped[str] = mapped_column(String(30), nullable=False, default="openrouter")
    model: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    usd_per_1m_in: Mapped[float] = mapped_column(Numeric(12, 6), nullable=False, default=0)
    usd_per_1m_out: Mapped[float] = mapped_column(Numeric(12, 6), nullable=False, default=0)
    # Permite manter o histórico de preço: a resolução pega a linha mais
    # recente do modelo.
    vigente_desde: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now()
    )
