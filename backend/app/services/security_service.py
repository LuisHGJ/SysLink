"""Registro de eventos de segurança — ponto único de escrita.

Quem defende a aplicação chama `record_event` no exato momento em que a
defesa atua (token inválido, login errado, rate limit, teto de gasto,
cota de perfis). A aba de Guardrails lê o resultado depois.

Princípio: **gravar evento nunca pode derrubar a request**. Falha vira
warning e a resposta ao usuário segue exatamente como antes.
"""
import hashlib

import structlog
from sqlalchemy.orm import Session

from app.config import settings
from app.logging_config import get_logger
from app.repositories.security_repository import SecurityRepository

logger = get_logger(__name__)


def current_request_id() -> str | None:
    """`request_id` da request atual (contextvars do structlog)."""
    try:
        return structlog.contextvars.get_contextvars().get("request_id")
    except Exception:  # pragma: no cover — contextvars sempre disponível
        return None


def ip_hash(request) -> str | None:
    """Hash do IP do cliente — nunca o IP cru (correlaciona sem PII).

    O SECRET_KEY entra como sal: o hash não é reversível por dicionário de
    IPs, mas continua igual entre eventos do mesmo cliente.
    """
    if request is None:
        return None
    ip = request.client.host if request.client else None
    if not ip:
        return None
    return hashlib.sha256(f"{settings.secret_key}:{ip}".encode()).hexdigest()[:32]


def record_event(
    db: Session | None,
    kind: str,
    *,
    request=None,
    user_id: int | None = None,
    detail: str | None = None,
) -> None:
    """Grava um evento de segurança (nunca levanta exceção)."""
    if db is None:
        return  # job sem sessão: não há onde gravar, e não é erro
    try:
        SecurityRepository(db, user_id).record(
            kind=kind,
            route=str(request.url.path)[:160] if request is not None else None,
            request_id=current_request_id(),
            ip_hash=ip_hash(request),
            detail=detail[:200] if detail else None,
        )
    except Exception as exc:  # noqa: BLE001 — telemetria não derruba nada
        logger.warning("security_event_record_failed", kind=kind, error=str(exc))
