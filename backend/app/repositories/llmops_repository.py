"""Repository do painel LLMOps — leitura de `ai_calls` por usuário.

Toda query filtra por `user_id`: o painel de um usuário nunca mostra
chamada de outro (mesmo isolamento do resto do CRM).

As agregações (percentil, bucket de tempo) são feitas em Python sobre as
linhas do período, e não em SQL, por um motivo específico: a suíte roda em
SQLite (`percentile_cont` e `date_trunc` não existem lá) e a alternativa
seria ter dois caminhos de query, um deles nunca testado. Para o volume de
um lab pessoal a diferença é irrelevante; a nota para trocar por SQL está
no `Contexto_IA.md` §13.
"""
from datetime import datetime

from sqlalchemy.orm import Session

from app.models.ai_call_model import AiCall

# Colunas usadas nas agregações — evita carregar previews (TEXT) sem uso.
_AGG_COLUMNS = (
    AiCall.created_at,
    AiCall.feature,
    AiCall.provider,
    AiCall.model,
    AiCall.status,
    AiCall.latency_ms,
    AiCall.tokens_in,
    AiCall.tokens_out,
    AiCall.cost_usd,
    AiCall.guardrail,
)


class LlmopsRepository:
    def __init__(self, db: Session, user_id: int):
        self.db = db
        self.user_id = user_id

    def _scoped(self):
        return self.db.query(AiCall).filter(AiCall.user_id == self.user_id)

    def get_call(self, call_id: int):
        """Chamada do usuário pelo id (None = não existe ou é de outro)."""
        return self._scoped().filter(AiCall.id == call_id).first()

    def rows_between(self, since: datetime):
        """Linhas do período, só com as colunas de agregação."""
        return (
            self._scoped()
            .filter(AiCall.created_at >= since)
            .with_entities(*_AGG_COLUMNS)
            .order_by(AiCall.created_at.asc())
            .all()
        )

    def list_calls(
        self,
        since: datetime,
        feature: str | None = None,
        status: str | None = None,
        offset: int = 0,
        limit: int = 50,
    ) -> tuple[list[AiCall], int]:
        """Página de chamadas (mais recentes primeiro) + total do filtro."""
        query = self._scoped().filter(AiCall.created_at >= since)
        if feature:
            query = query.filter(AiCall.feature == feature)
        if status:
            query = query.filter(AiCall.status == status)
        total = query.count()
        itens = (
            query.order_by(AiCall.id.desc()).offset(offset).limit(limit).all()
        )
        return itens, total

    def features(self) -> list[str]:
        """Features que já apareceram para este usuário (filtro da tabela)."""
        rows = (
            self.db.query(AiCall.feature)
            .filter(AiCall.user_id == self.user_id)
            .distinct()
            .all()
        )
        return sorted(row[0] for row in rows)
