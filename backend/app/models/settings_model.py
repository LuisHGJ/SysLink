"""Model SQLAlchemy para as configurações do usuário (tela de abordagem).

Linha única por usuário: preço do site de bio + dados do vendedor que
o prompt de geração de mensagens injeta em tempo de execução (o preço
NUNCA vive em arquivo de contexto — ele muda e o .md ficaria velho).
"""
from datetime import datetime
from decimal import Decimal

from sqlalchemy import DateTime, ForeignKey, Integer, Numeric, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class UserSettings(Base):
    __tablename__ = "user_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id"), nullable=False, unique=True, index=True
    )
    # Preço do site de bio (NULL = não configurado → a IA não cita valores).
    preco: Mapped[Decimal | None] = mapped_column(Numeric(10, 2), nullable=True)
    nome_vendedor: Mapped[str | None] = mapped_column(String(255), nullable=True)
    empresa: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # Instrução de estilo que sobrescreve o tom padrão do contexto.
    tom_voz: Mapped[str | None] = mapped_column(String(500), nullable=True)
    atualizado_em: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now(), onupdate=func.now()
    )
