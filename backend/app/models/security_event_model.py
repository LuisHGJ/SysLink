"""Model de eventos de segurança — 401/403/429 e sinais de abuso.

A aba **Guardrails e segurança** do painel `/llmops` lê daqui. Sem esta
tabela, "segurança" na tela seria só texto: o evento precisa ser GRAVADO
no momento em que a defesa atua (login errado, token inválido, rate limit,
teto de gasto, cota de perfis).

Regras:
- `user_id` é nullable: rate limit de auth acontece ANTES de saber quem é;
- o IP nunca é gravado cru — só `ip_hash` (sha256 com o SECRET_KEY), o
  suficiente para correlacionar tentativas sem guardar dado pessoal;
- gravação é acessória: falhar aqui vira warning e a request segue.
"""
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base

# Tipos usados pelo produto (a tela agrupa por eles).
SECURITY_KINDS = (
    "login_failed",
    "invalid_token",
    "rate_limited",
    "quota_exceeded",
    "budget_exceeded",
)


class SecurityEvent(Base):
    __tablename__ = "security_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    # NULL quando o evento acontece antes da autenticação (ex.: rate limit).
    user_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id"), nullable=True, index=True
    )
    # sha256(SECRET_KEY + ip)[:32] — correlaciona sem guardar o IP.
    ip_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # login_failed | invalid_token | rate_limited | quota_exceeded | budget_exceeded
    kind: Mapped[str] = mapped_column(String(30), nullable=False, index=True)
    route: Mapped[str | None] = mapped_column(String(160), nullable=True)
    # Mesmo id do log e do problem+json (`instance`).
    request_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    # Texto curto e SEGURO (nunca token, senha ou e-mail cru).
    detail: Mapped[str | None] = mapped_column(String(200), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now(), index=True
    )
