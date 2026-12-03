"""Modelos do assistente conversacional: conversas e mensagens.

Diferente do copiloto (histórico por lead), aqui o histórico é por
**thread**: uma conversa livre com o assistente, com várias perguntas,
que sobrevive a recarregar a página. Toda query é filtrada por `user_id`
— conversa de outro usuário não existe para ninguém.
"""
from datetime import datetime

from sqlalchemy import JSON, DateTime, ForeignKey, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class AssistantThread(Base):
    __tablename__ = "assistant_threads"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id"), nullable=False, index=True
    )
    # Primeiros caracteres da primeira pergunta — só para a lista de conversas.
    titulo: Mapped[str] = mapped_column(String(120), nullable=False)
    criado_em: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now()
    )
    # Ordena a lista e define a idade da thread (retenção).
    atualizado_em: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now(), onupdate=func.now()
    )


class AssistantMessage(Base):
    __tablename__ = "assistant_messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    thread_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("assistant_threads.id"), nullable=False, index=True
    )
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id"), nullable=False, index=True
    )
    role: Mapped[str] = mapped_column(String(20), nullable=False)  # user | assistant
    content: Mapped[str] = mapped_column(Text, nullable=False)
    # Rastro das ferramentas e citações da resposta — o que a UI redesenha
    # ao reabrir a conversa. None nas mensagens do usuário.
    ferramentas: Mapped[list | None] = mapped_column(JSON, nullable=True)
    citacoes: Mapped[list | None] = mapped_column(JSON, nullable=True)
    # Chamada de IA do turno (👍/👎), como em `messages.call_id`.
    call_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    criado_em: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now()
    )
