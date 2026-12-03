"""Repository de mensagens — acesso a dados via SQLAlchemy.

Persiste o histórico de conversas por usuário e por lead. TODA query é
filtrada por `user_id`: uma conversa pertence a um único usuário e nunca
aparece nas listagens dos demais (mesmo escopo do `LeadRepository`).

A ordenação é por `id` crescente (e não por `criado_em`): o timestamp do
`server_default` tem precisão de segundo no SQLite e empates comuns em
mensagens seguidas dariam ordem instável.
"""
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.lead_model import Lead
from app.models.message_model import Message


class MessageRepository:
    def __init__(self, db: Session, user_id: int):
        self.db = db
        self.user_id = user_id

    def _scoped(self):
        return self.db.query(Message).filter(Message.user_id == self.user_id)

    def by_lead(self, lead_id: int) -> list[Message]:
        """Todas as mensagens de uma conversa com um lead, na ordem da troca."""
        return (
            self._scoped()
            .filter(Message.lead_id == lead_id)
            .order_by(Message.id.asc())
            .all()
        )

    def transcript(self, lead_id: int, limite: int = 30) -> list[Message]:
        """Últimas mensagens da conversa com um lead, em ordem cronológica.

        O assistente lê o FIM da conversa (é o que interessa para resumir);
        o teto evita mandar um histórico inteiro para o modelo.
        """
        rows = (
            self._scoped()
            .filter(Message.lead_id == lead_id)
            .order_by(Message.id.desc())
            .limit(limite)
            .all()
        )
        return list(reversed(rows))

    def list_all(self) -> list[Message]:
        """Todas as mensagens do usuário (de todos os leads), mais recentes primeiro."""
        return self._scoped().order_by(Message.id.desc()).all()

    def conversations(self) -> list[dict]:
        """Resumo das conversas do usuário — só leads COM histórico.

        Uma linha por lead (total de mensagens + última atividade), da
        conversa mais nova para a mais antiga. Lead apagado é ignorado.
        """
        rows = (
            self.db.query(
                Message.lead_id.label("lead_id"),
                func.count(Message.id).label("total"),
                func.max(Message.criado_em).label("ultima_em"),
            )
            .filter(
                Message.user_id == self.user_id,
                Message.lead_id.isnot(None),
            )
            .group_by(Message.lead_id)
            .order_by(func.max(Message.id).desc())
            .all()
        )
        if not rows:
            return []

        leads = {
            lead.id: lead
            for lead in self.db.query(Lead).filter(
                Lead.user_id == self.user_id,
                Lead.id.in_([row.lead_id for row in rows]),
            )
        }
        return [
            {
                "lead_id": row.lead_id,
                "nome": leads[row.lead_id].nome,
                "empresa": leads[row.lead_id].empresa,
                "instagram": leads[row.lead_id].instagram,
                "produto": leads[row.lead_id].produto,
                "status": leads[row.lead_id].status,
                "total": row.total,
                "ultima_em": row.ultima_em,
            }
            for row in rows
            if row.lead_id in leads
        ]

    def create(self, data: dict) -> Message:
        """Salva uma mensagem no histórico (commit imediato).

        Idempotente por lead: se a ÚLTIMA mensagem da conversa for idêntica
        (mesmo autor + mesmo texto), devolve a existente em vez de duplicar.
        Cobre o re-run de efeito do React StrictMode e duplo clique — a
        abertura da conversa é enviada de forma "fire-and-forget".
        """
        lead_id = data.get("lead_id")
        if lead_id is not None:
            existentes = self.by_lead(lead_id)
            last = existentes[-1] if existentes else None
            if (
                last is not None
                and last.autor == data["autor"]
                and last.texto == data["texto"]
            ):
                return last
        return self.create_many([data])[0]

    def create_many(self, itens: list[dict]) -> list[Message]:
        """Salva várias mensagens num ÚNICO commit (ordem preservada).

        Usado pelo `reply` para gravar a fala do cliente e a sugestão da
        IA juntas: ou as duas entram, ou nenhuma entra.
        """
        msgs = [
            Message(
                user_id=self.user_id,
                lead_id=item.get("lead_id"),
                autor=item["autor"],
                texto=item["texto"],
                raciocinio=item.get("raciocinio") or None,
                call_id=item.get("call_id"),
            )
            for item in itens
        ]
        self.db.add_all(msgs)
        self.db.commit()
        for msg in msgs:
            self.db.refresh(msg)
        return msgs

    def clear_by_lead(self, lead_id: int) -> int:
        """Apaga toda a conversa com um lead ("Nova conversa"). Devolve o total."""
        removed = (
            self._scoped()
            .filter(Message.lead_id == lead_id)
            .delete(synchronize_session=False)
        )
        self.db.commit()
        return removed
