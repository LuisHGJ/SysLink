"""Model SQLAlchemy para histórico de mensagens de abordagem.

Cada mensagem trocada com um lead é persistida para que o histórico
reapareça quando o usuário voltar a abrir a abordagem daquele lead.
O campo `raciocinio` guarda o raciocínio da IA junto com a sugestão,
para o card voltar completo ao recarregar a conversa.
"""
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class Message(Base):
    __tablename__ = "messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id"), nullable=False, index=True
    )
    lead_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("leads.id"), nullable=True, index=True
    )
    autor: Mapped[str] = mapped_column(
        String(20), nullable=False  # "cliente" ou "vendedor"
    )
    texto: Mapped[str] = mapped_column(Text, nullable=False)
    # Só para mensagens do vendedor (sugestão da IA); None no resto.
    raciocinio: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Chamada de IA que gerou a sugestão (`ai_calls.id`). É o que deixa o
    # 👍/👎 funcionar DEPOIS de recarregar a conversa. Sem FK de propósito:
    # a telemetria é descartável e apagá-la não pode travar o histórico.
    call_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    criado_em: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now()
    )
