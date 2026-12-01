"""Repository dos eventos de segurança (tabela `security_events`).

Duas responsabilidades: gravar o evento (sem nunca derrubar a request que
estava sendo defendida) e listar o período para a aba de Guardrails.
"""
from datetime import datetime

from sqlalchemy.orm import Session

from app.logging_config import get_logger
from app.models.security_event_model import SecurityEvent

logger = get_logger(__name__)

# Colunas da agregação/lista (o `detail` é curto, mas não é necessário
# para contar por tipo).
_LIST_COLUMNS = (
    SecurityEvent.kind,
    SecurityEvent.created_at,
    SecurityEvent.route,
    SecurityEvent.request_id,
    SecurityEvent.detail,
)


class SecurityRepository:
    def __init__(self, db: Session, user_id: int | None = None):
        self.db = db
        self.user_id = user_id

    def record(
        self,
        *,
        kind: str,
        route: str | None = None,
        request_id: str | None = None,
        ip_hash: str | None = None,
        detail: str | None = None,
    ) -> SecurityEvent | None:
        """Grava um evento. Devolve None se a gravação falhar."""
        try:
            row = SecurityEvent(
                user_id=self.user_id,
                kind=kind,
                route=route,
                request_id=request_id,
                ip_hash=ip_hash,
                detail=detail,
            )
            self.db.add(row)
            self.db.commit()
            self.db.refresh(row)
            return row
        except Exception as exc:  # noqa: BLE001 — telemetria não derruba nada
            logger.warning("security_event_persist_failed", kind=kind, error=str(exc))
            try:
                self.db.rollback()
            except Exception:  # pragma: no cover — sessão já inutilizável
                pass
            return None

    def rows_between(self, since: datetime):
        """Eventos do usuário desde `since`, mais recentes primeiro."""
        return (
            self.db.query(SecurityEvent)
            .filter(
                SecurityEvent.user_id == self.user_id,
                SecurityEvent.created_at >= since,
            )
            .with_entities(*_LIST_COLUMNS)
            .order_by(SecurityEvent.id.desc())
            .all()
        )
