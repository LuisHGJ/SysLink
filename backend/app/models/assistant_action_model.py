"""Proposta de alteração de lead feita pelo assistente.

O modelo NUNCA escreve direto: ele chama `propor_alteracao_lead`, que grava
uma linha aqui com o `antes`/`depois`. A alteração só acontece quando o
usuário confirma na tela. `antes` fica guardado como auditoria — é o que
permite reverter à mão e provar o que mudou.
"""
from datetime import datetime

from sqlalchemy import JSON, DateTime, ForeignKey, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class AssistantAction(Base):
    __tablename__ = "assistant_actions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id"), nullable=False, index=True
    )
    lead_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("leads.id"), nullable=False, index=True
    )
    # Valores antes e depois (somente os campos que a proposta toca).
    antes: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    depois: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    # pendente -> confirmada | descartada | expirada (uso único).
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="pendente", index=True
    )
    # Chamada de IA que gerou a proposta (telemetria/auditoria).
    call_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    criado_em: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now()
    )
    expira_em: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    confirmado_em: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
