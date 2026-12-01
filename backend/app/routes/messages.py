"""Rotas de mensagens de abordagem - copiloto de vendas via IA.

Além do `POST /reply` (geração da sugestão), esta rota expõe o histórico
da conversa POR LEAD: leitura (`GET /lead/{id}`), avulso (`POST /`) e
limpeza da conversa (`DELETE /lead/{id}`). Tudo escopado pelo usuário
autenticado — lead alheio/inexistente responde 404 (não vaza existência).
"""

from fastapi import APIRouter, Depends, Response
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies.auth import get_current_user
from app.dependencies.rate_limit import rate_limit_user
from app.exceptions import NotFoundError
from app.models.user_model import User
from app.repositories.feedback_repository import FeedbackRepository
from app.repositories.lead_repository import LeadRepository
from app.repositories.message_repository import MessageRepository
from app.repositories.settings_repository import SettingsRepository
from app.schemas.message_schema import (
    ConversationSummary,
    ReplyRequest,
    ReplyResponse,
    SaveMessageRequest,
    StoredMessage,
)
from app.services.message_service import MessageService
from app.services.rag_service import RagService

# IA + configuracoes do usuario: autenticacao e cota por user_id.
router = APIRouter(
    prefix="/api/v1/messages",
    tags=["messages"],
    dependencies=[Depends(rate_limit_user)],
)


def _get_service(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> MessageService:
    # Preco/dados injetados no prompt vem das configuracoes do usuario;
    # a ficha do lead (lead_id opcional) vem do repositorio ja escopado;
    # o historico persiste pelo message_repository do MESMO usuario;
    # o bloco de contexto do lead e montado por RAG (lead_chunks).
    return MessageService(
        SettingsRepository(db, user.id),
        LeadRepository(db, user.id),
        MessageRepository(db, user.id),
        RagService(db, user.id),
    )


def _get_repos(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> tuple[LeadRepository, MessageRepository]:
    """Repositórios já escopados pelo usuário autenticado."""
    return LeadRepository(db, user.id), MessageRepository(db, user.id)


def _get_feedback_repo(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> FeedbackRepository:
    return FeedbackRepository(db, user.id)


def _to_stored(msg, rating: str | None = None) -> StoredMessage:
    return StoredMessage(
        autor=msg.autor,
        texto=msg.texto,
        raciocinio=msg.raciocinio,
        call_id=msg.call_id,
        rating=rating,
    )


@router.post("/reply", response_model=ReplyResponse)
async def reply(
    data: ReplyRequest,
    service: MessageService = Depends(_get_service),
):
    """Gera a proxima mensagem do vendedor para a fala atual do cliente."""
    return await service.reply(data)


@router.get("/conversations", response_model=list[ConversationSummary])
async def list_conversations(
    repos: tuple[LeadRepository, MessageRepository] = Depends(_get_repos),
):
    """Leads com histórico de conversa, da atividade mais recente para a mais antiga."""
    _, message_repo = repos
    return [ConversationSummary(**row) for row in message_repo.conversations()]


@router.get("/lead/{lead_id}", response_model=list[StoredMessage])
async def load_conversation(
    lead_id: int,
    repos: tuple[LeadRepository, MessageRepository] = Depends(_get_repos),
    feedback: FeedbackRepository = Depends(_get_feedback_repo),
):
    """Carrega o historico da conversa com um lead (ordem da troca).

    Cada sugestão volta com `call_id` e o voto já dado (`rating`): sem isso
    o 👍/👎 desapareceria da tela ao reabrir a conversa.
    """
    lead_repo, message_repo = repos
    if lead_repo.get_by_id(lead_id) is None:
        raise NotFoundError("Lead não encontrado")
    mensagens = message_repo.by_lead(lead_id)
    votos = feedback.ratings_by_call(
        [m.call_id for m in mensagens if m.call_id is not None]
    )
    return [_to_stored(m, votos.get(m.call_id)) for m in mensagens]


@router.post("", response_model=StoredMessage, status_code=201)
async def save_message(
    data: SaveMessageRequest,
    repos: tuple[LeadRepository, MessageRepository] = Depends(_get_repos),
):
    """Salva uma mensagem avulsa no historico (abertura da conversa)."""
    lead_repo, message_repo = repos
    if data.lead_id is not None and lead_repo.get_by_id(data.lead_id) is None:
        raise NotFoundError("Lead não encontrado")
    msg = message_repo.create(
        {
            "autor": data.autor,
            "texto": data.texto,
            "lead_id": data.lead_id,
            "raciocinio": data.raciocinio,
            "call_id": data.call_id,
        }
    )
    return _to_stored(msg)


@router.delete("/lead/{lead_id}", status_code=204)
async def clear_conversation(
    lead_id: int,
    repos: tuple[LeadRepository, MessageRepository] = Depends(_get_repos),
):
    """Apaga toda a conversa com o lead ("Nova conversa")."""
    lead_repo, message_repo = repos
    if lead_repo.get_by_id(lead_id) is None:
        raise NotFoundError("Lead não encontrado")
    message_repo.clear_by_lead(lead_id)
    return Response(status_code=204)
