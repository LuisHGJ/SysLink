"""Rotas do assistente conversacional (chat + histórico + confirmação).

Tudo exige auth e rate limit por usuário. O histórico é persistido por
thread; a escrita só acontece em `/actions/{id}/confirm`, depois do clique
do usuário — o chat apenas cria propostas.
"""
from fastapi import APIRouter, Depends, Response
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies.auth import get_current_user
from app.dependencies.rate_limit import rate_limit_user
from app.models.user_model import User
from app.repositories.ai_call_repository import AiCallRepository
from app.repositories.assistant_repository import AssistantRepository
from app.repositories.feedback_repository import FeedbackRepository
from app.repositories.lead_repository import LeadRepository
from app.repositories.message_repository import MessageRepository
from app.schemas.assistant_schema import (
    ActionResponse,
    ChatRequest,
    ChatResponse,
    StoredTurn,
    ThreadSummary,
)
from app.services.assistant_service import AssistantService
from app.services.rag_service import RagService

router = APIRouter(
    prefix="/api/v1/assistant",
    tags=["assistant"],
    dependencies=[Depends(rate_limit_user)],
)


def _get_service(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> AssistantService:
    # Todos os repositories nascem escopados pelo usuário autenticado.
    return AssistantService(
        db=db,
        user_id=user.id,
        lead_repo=LeadRepository(db, user.id),
        message_repo=MessageRepository(db, user.id),
        rag=RagService(db, user.id),
        ai_calls=AiCallRepository(db, user.id),
        repository=AssistantRepository(db, user.id),
        feedback=FeedbackRepository(db, user.id),
    )


@router.post("/chat", response_model=ChatResponse)
async def chat(
    data: ChatRequest,
    service: AssistantService = Depends(_get_service),
):
    """Responde uma pergunta rodando o loop de ferramentas sobre o CRM."""
    return await service.chat(data)


@router.post("/actions/{action_id}/confirm", response_model=ActionResponse)
async def confirm_action(
    action_id: int,
    service: AssistantService = Depends(_get_service),
):
    """Aplica a alteração proposta (só depois do clique do usuário)."""
    return await service.confirm_action(action_id)


@router.post("/actions/{action_id}/cancel", response_model=ActionResponse)
async def cancel_action(
    action_id: int,
    service: AssistantService = Depends(_get_service),
):
    """Descarta a proposta sem alterar nada."""
    return await service.cancel_action(action_id)


@router.get("/threads", response_model=list[ThreadSummary])
async def list_threads(service: AssistantService = Depends(_get_service)):
    """Conversas do usuário, da mais recente para a mais antiga."""
    return service.list_threads()


@router.get("/threads/{thread_id}", response_model=list[StoredTurn])
async def get_thread(
    thread_id: int,
    service: AssistantService = Depends(_get_service),
):
    """Mensagens de uma conversa (para reidratar a tela)."""
    return service.thread_messages(thread_id)


@router.delete("/threads/{thread_id}", status_code=204)
async def delete_thread(
    thread_id: int,
    service: AssistantService = Depends(_get_service),
):
    """Apaga a conversa (LGPD: o usuário controla o próprio histórico)."""
    service.delete_thread(thread_id)
    return Response(status_code=204)
