"""Repository de leads — acesso a dados via SQLAlchemy.

Todas as queries são filtradas por `user_id`: um lead pertence a um
único usuário e nunca aparece nas listagens dos demais.
"""
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.models.lead_chunk_model import LeadChunk
from app.models.lead_model import Lead
from app.models.message_model import Message
from app.schemas.lead_schema import LeadCreate, LeadPatch, LeadUpdate


class LeadRepository:
    def __init__(self, db: Session, user_id: int):
        self.db = db
        self.user_id = user_id

    def _scoped(self):
        return self.db.query(Lead).filter(Lead.user_id == self.user_id)

    def find_by_instagram(self, instagram: str) -> Lead | None:
        """Busca lead do usuário atual pelo Instagram (case-insensitive).

        String vazia devolve None: `ILIKE ''` casa com QUALQUER valor — sem
        essa guarda, criar um lead sem Instagram "encontrava" um lead
        aleatório e a criação virava no-op. `%`/`_` são escapados para o
        termo ser literal (não curinga).
        """
        instagram_normalized = instagram.strip().lower() if instagram else ""
        if not instagram_normalized:
            return None
        escaped = (
            instagram_normalized.replace("\\", "\\\\")
            .replace("%", "\\%")
            .replace("_", "\\_")
        )
        return (
            self._scoped()
            .filter(Lead.instagram.isnot(None))
            .filter(Lead.instagram.ilike(escaped, escape="\\"))
            .first()
        )

    def create(self, data: LeadCreate) -> Lead:
        lead = Lead(**data.model_dump(), user_id=self.user_id)
        self.db.add(lead)
        self.db.commit()
        self.db.refresh(lead)
        return lead

    def list_all(self) -> list[Lead]:
        return self._scoped().order_by(Lead.id.desc()).all()

    def get_by_id(self, lead_id: int) -> Lead | None:
        return self._scoped().filter(Lead.id == lead_id).first()

    def without_chunks(self) -> list[Lead]:
        """Leads do usuário que ainda NÃO têm nenhum chunk no índice do RAG.

        Backfill preguiçoso: uma query com EXISTS correlacionado devolve só
        o que falta. Base já indexada → lista vazia, sem carregar os leads
        na memória (diferente de comparar contagens depois de `list_all`).
        """
        indexado = (
            self.db.query(LeadChunk.id)
            .filter(LeadChunk.lead_id == Lead.id)
            .exists()
        )
        return self._scoped().filter(~indexado).all()

    # ── Consultas do assistente ─────────────────────────────────────
    def count(self) -> int:
        return self._scoped().count()

    def search(
        self,
        *,
        produto: str | None = None,
        status: str | None = None,
        status_excluir: list[str] | None = None,
        dificuldade: str | None = None,
        termo: str | None = None,
        limite: int = 10,
    ) -> tuple[list[Lead], int]:
        """Leads filtrados + total ANTES do limite (para o assistente citar).

        Mesmo escopo do CRUD (`_scoped`): nenhum dado de outro usuário sai
        daqui. `termo` é literal — `%` e `_` são escapados para não virarem
        curinga numa busca do usuário.
        """
        query = self._scoped()
        if produto:
            query = query.filter(Lead.produto == produto)
        if status:
            query = query.filter(Lead.status == status)
        if status_excluir:
            query = query.filter(Lead.status.notin_(status_excluir))
        if dificuldade:
            query = query.filter(Lead.dificuldade == dificuldade)
        if termo and termo.strip():
            escaped = (
                termo.strip().lower().replace("\\", "\\\\").replace("%", "\\%")
                .replace("_", "\\_")
            )
            padrao = f"%{escaped}%"
            query = query.filter(
                or_(
                    Lead.nome.ilike(padrao, escape="\\"),
                    Lead.empresa.ilike(padrao, escape="\\"),
                    Lead.instagram.ilike(padrao, escape="\\"),
                    Lead.contato.ilike(padrao, escape="\\"),
                )
            )
        total = query.count()
        return query.order_by(Lead.id.desc()).limit(limite).all(), total

    def funnel(self, agrupar_por: str = "status") -> list[dict]:
        """Contagem de leads por status, produto ou dificuldade."""
        colunas = {
            "status": Lead.status,
            "produto": Lead.produto,
            "dificuldade": Lead.dificuldade,
        }
        coluna = colunas.get(agrupar_por, Lead.status)
        contagem = func.count(Lead.id)
        rows = (
            self._scoped()
            .with_entities(coluna, contagem)
            .group_by(coluna)
            .order_by(contagem.desc())
            .all()
        )
        return [{"chave": chave, "total": total} for chave, total in rows]

    def loss_reasons(self, limite: int = 5) -> list[dict]:
        """Motivos de perda mais frequentes (só textos não vazios)."""
        contagem = func.count(Lead.id)
        rows = (
            self._scoped()
            .filter(Lead.motivo_perda.isnot(None), Lead.motivo_perda != "")
            .with_entities(Lead.motivo_perda, contagem)
            .group_by(Lead.motivo_perda)
            .order_by(contagem.desc())
            .limit(limite)
            .all()
        )
        return [
            {"motivo": (motivo or "")[:120], "total": total}
            for motivo, total in rows
        ]

    def update(self, lead_id: int, data: LeadUpdate) -> Lead | None:
        lead = self.get_by_id(lead_id)
        if not lead:
            return None
        for field, value in data.model_dump().items():
            setattr(lead, field, value)
        self.db.commit()
        self.db.refresh(lead)
        return lead

    def patch(self, lead_id: int, data: LeadPatch) -> Lead | None:
        lead = self.get_by_id(lead_id)
        if not lead:
            return None
        update_data = data.model_dump(exclude_unset=True)
        for field, value in update_data.items():
            setattr(lead, field, value)
        self.db.commit()
        self.db.refresh(lead)
        return lead

    def delete(self, lead_id: int) -> bool:
        lead = self.get_by_id(lead_id)
        if not lead:
            return False
        # O histórico (messages.lead_id) e o índice do RAG
        # (lead_chunks.lead_id) têm FK para leads e o banco não tem
        # ON DELETE CASCADE — sem apagar junto, deletar um lead com
        # conversa viraria IntegrityError (500).
        self.db.query(Message).filter(
            Message.lead_id == lead_id, Message.user_id == self.user_id
        ).delete(synchronize_session=False)
        self.db.query(LeadChunk).filter(
            LeadChunk.lead_id == lead_id, LeadChunk.user_id == self.user_id
        ).delete(synchronize_session=False)
        self.db.delete(lead)
        self.db.commit()
        return True
