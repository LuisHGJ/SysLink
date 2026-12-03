"""Repository do assistente — threads, mensagens e propostas de alteração.

Toda query de thread/mensagem é filtrada por `user_id` (defesa em
profundidade: o `thread_id` vem do cliente). Ações também: confirmar a
proposta de outro usuário responde 404, nunca aplica.
"""
from datetime import UTC, datetime, timedelta

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.assistant_action_model import AssistantAction
from app.models.assistant_thread_model import AssistantMessage, AssistantThread

# Proposta que ninguém confirmou não vale para sempre.
ACTION_TTL_MINUTES = 10


class AssistantRepository:
    def __init__(self, db: Session, user_id: int | None = None):
        self.db = db
        self.user_id = user_id

    # ── Threads ─────────────────────────────────────────────────────
    def _threads(self):
        query = self.db.query(AssistantThread)
        if self.user_id is not None:
            query = query.filter(AssistantThread.user_id == self.user_id)
        return query

    def create_thread(self, titulo: str) -> AssistantThread:
        thread = AssistantThread(user_id=self.user_id, titulo=titulo[:120])
        self.db.add(thread)
        self.db.commit()
        self.db.refresh(thread)
        return thread

    def get_thread(self, thread_id: int) -> AssistantThread | None:
        return self._threads().filter(AssistantThread.id == thread_id).first()

    def list_threads(self, limite: int = 30) -> list[dict]:
        """Resumo das conversas, da mais recente para a mais antiga."""
        rows = (
            self._threads()
            .order_by(AssistantThread.atualizado_em.desc(), AssistantThread.id.desc())
            .limit(limite)
            .all()
        )
        contagens = {
            thread_id: total
            for thread_id, total in self.db.query(
                AssistantMessage.thread_id,
                func.count(AssistantMessage.id),
            )
            .filter(AssistantMessage.thread_id.in_([r.id for r in rows] or [-1]))
            .group_by(AssistantMessage.thread_id)
            .all()
        }
        return [
            {
                "id": thread.id,
                "titulo": thread.titulo,
                "atualizado_em": thread.atualizado_em,
                "total": contagens.get(thread.id, 0),
            }
            for thread in rows
        ]

    def touch(self, thread: AssistantThread) -> None:
        thread.atualizado_em = datetime.now(UTC).replace(tzinfo=None)
        self.db.commit()

    def delete_thread(self, thread_id: int) -> bool:
        thread = self.get_thread(thread_id)
        if thread is None:
            return False
        self._messages().filter(AssistantMessage.thread_id == thread_id).delete(
            synchronize_session=False
        )
        self.db.delete(thread)
        self.db.commit()
        return True

    # ── Mensagens ───────────────────────────────────────────────────
    def _messages(self):
        query = self.db.query(AssistantMessage)
        if self.user_id is not None:
            query = query.filter(AssistantMessage.user_id == self.user_id)
        return query

    def add_message(
        self,
        thread_id: int,
        role: str,
        content: str,
        *,
        ferramentas: list | None = None,
        citacoes: list | None = None,
        call_id: int | None = None,
    ) -> AssistantMessage:
        msg = AssistantMessage(
            thread_id=thread_id,
            user_id=self.user_id,
            role=role,
            content=content,
            ferramentas=ferramentas,
            citacoes=citacoes,
            call_id=call_id,
        )
        self.db.add(msg)
        self.db.commit()
        self.db.refresh(msg)
        return msg

    def messages(self, thread_id: int, limite: int = 12) -> list[AssistantMessage]:
        """Últimas mensagens da thread, em ordem cronológica."""
        rows = (
            self._messages()
            .filter(AssistantMessage.thread_id == thread_id)
            .order_by(AssistantMessage.id.desc())
            .limit(limite)
            .all()
        )
        return list(reversed(rows))

    # ── Propostas de alteração ──────────────────────────────────────
    def create_action(
        self,
        lead_id: int,
        antes: dict,
        depois: dict,
        *,
        call_id: int | None = None,
    ) -> AssistantAction:
        action = AssistantAction(
            user_id=self.user_id,
            lead_id=lead_id,
            antes=antes,
            depois=depois,
            call_id=call_id,
            expira_em=datetime.now(UTC).replace(tzinfo=None)
            + timedelta(minutes=ACTION_TTL_MINUTES),
        )
        self.db.add(action)
        self.db.commit()
        self.db.refresh(action)
        return action

    def get_action(self, action_id: int) -> AssistantAction | None:
        query = self.db.query(AssistantAction).filter(
            AssistantAction.id == action_id
        )
        if self.user_id is not None:
            query = query.filter(AssistantAction.user_id == self.user_id)
        return query.first()

    def set_action_status(self, action: AssistantAction, status: str) -> None:
        action.status = status
        if status == "confirmada":
            action.confirmado_em = datetime.now(UTC).replace(tzinfo=None)
        self.db.commit()

    # ── Retenção ────────────────────────────────────────────────────
    def purge_before(self, cutoff) -> int:
        """Apaga threads (e mensagens) sem atividade desde `cutoff`."""
        try:
            ids = [
                row[0]
                for row in self.db.query(AssistantThread.id)
                .filter(AssistantThread.atualizado_em < cutoff)
                .all()
            ]
            if not ids:
                return 0
            self.db.query(AssistantMessage).filter(
                AssistantMessage.thread_id.in_(ids)
            ).delete(synchronize_session=False)
            apagadas = (
                self.db.query(AssistantThread)
                .filter(AssistantThread.id.in_(ids))
                .delete(synchronize_session=False)
            )
            self.db.commit()
            return apagadas
        except Exception:  # noqa: BLE001 — purga é acessória
            self.db.rollback()
            return 0
