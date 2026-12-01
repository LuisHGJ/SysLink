"""Repository do feedback humano de IA — leitura e escrita por usuário.

Escrita é **upsert** por (usuário, chamada): clicar 👍 e depois 👎 troca o
voto, não cria dois. Sem isso a taxa de aprovação viraria "quantos
cliques", não "quantas respostas boas".
"""
from datetime import datetime

from sqlalchemy.orm import Session

from app.logging_config import get_logger
from app.models.ai_feedback_model import AiFeedback

logger = get_logger(__name__)


class FeedbackRepository:
    def __init__(self, db: Session, user_id: int):
        self.db = db
        self.user_id = user_id

    def upsert(
        self,
        *,
        ai_call_id: int,
        rating: str,
        prompt_version: str | None = None,
        lead_id: int | None = None,
        reason: str | None = None,
    ) -> AiFeedback:
        """Grava ou troca o voto da chamada e devolve a linha resultante."""
        row = (
            self.db.query(AiFeedback)
            .filter(
                AiFeedback.user_id == self.user_id,
                AiFeedback.ai_call_id == ai_call_id,
            )
            .first()
        )
        if row is None:
            row = AiFeedback(
                user_id=self.user_id,
                ai_call_id=ai_call_id,
                feature="copiloto",
                rating=rating,
                prompt_version=prompt_version,
                lead_id=lead_id,
                reason=reason,
            )
            self.db.add(row)
        else:
            row.rating = rating
            row.reason = reason
        self.db.commit()
        self.db.refresh(row)
        return row

    def ratings_by_call(self, call_ids: list[int]) -> dict[int, str]:
        """Voto do usuário por chamada — reidrata o 👍/👎 no histórico."""
        if not call_ids:
            return {}
        rows = (
            self.db.query(AiFeedback.ai_call_id, AiFeedback.rating)
            .filter(
                AiFeedback.user_id == self.user_id,
                AiFeedback.ai_call_id.in_(call_ids),
            )
            .all()
        )
        return {ai_call_id: rating for ai_call_id, rating in rows}

    def rows_between(self, since: datetime):
        """Feedback do período, mais recente primeiro."""
        return (
            self.db.query(AiFeedback)
            .filter(
                AiFeedback.user_id == self.user_id,
                AiFeedback.created_at >= since,
            )
            .order_by(AiFeedback.id.desc())
            .all()
        )
