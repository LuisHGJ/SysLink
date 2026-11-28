"""Repository de leads — acesso a dados via SQLAlchemy.

Todas as queries são filtradas por `user_id`: um lead pertence a um
único usuário e nunca aparece nas listagens dos demais.
"""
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
