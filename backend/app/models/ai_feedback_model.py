"""Model do feedback humano (👍/👎) sobre uma resposta de IA.

O painel mede custo e latência sozinho; qualidade só o humano mede. Cada
linha aponta para a chamada avaliada (`ai_calls.id`), o que permite cruzar
a nota com `prompt_version` — é assim que se responde "a versão nova do
prompt piorou?".

Regras:
- **um voto por chamada por usuário** (unique `user_id + ai_call_id`): o
  segundo clique ATUALIZA o primeiro, sem inflar a taxa de aprovação;
- `prompt_version` e `lead_id` são cópias da chamada no momento do voto:
  o feedback continua legível mesmo se a telemetria for limpa;
- `reason` é opcional e curto (é motivo, não conversa).
"""
from datetime import datetime

from sqlalchemy import (
    DateTime,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class AiFeedback(Base):
    __tablename__ = "ai_feedback"
    __table_args__ = (
        UniqueConstraint("user_id", "ai_call_id", name="uq_ai_feedback_user_call"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id"), nullable=False, index=True
    )
    ai_call_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("ai_calls.id"), nullable=False, index=True
    )
    feature: Mapped[str] = mapped_column(String(20), nullable=False, default="copiloto")
    # up | down
    rating: Mapped[str] = mapped_column(String(4), nullable=False)
    prompt_version: Mapped[str | None] = mapped_column(String(12), nullable=True)
    lead_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    reason: Mapped[str | None] = mapped_column(String(300), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now(), index=True
    )
