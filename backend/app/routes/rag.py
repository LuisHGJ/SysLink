"""Rotas do RAG sobre a base de leads.

`POST /search` é a busca semântica/híbrida crua (útil para a futura
assistente do CRM). `POST /reindex` reconstrói o índice do usuário.
Tudo escopado por `user_id` — nenhum chunk de outro usuário é recuperável.
"""
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies.auth import get_current_user
from app.dependencies.rate_limit import rate_limit_user
from app.models.user_model import User
from app.schemas.rag_schema import (
    ReindexResponse,
    SearchRequest,
    SearchResponse,
)
from app.services.rag_service import RagService

router = APIRouter(
    prefix="/api/v1/rag",
    tags=["rag"],
    dependencies=[Depends(rate_limit_user)],
)


def _get_service(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> RagService:
    # O service já nasce escopado: todos os repositories filtram por user_id.
    return RagService(db, user.id)


@router.post("/search", response_model=SearchResponse)
async def search(
    data: SearchRequest,
    service: RagService = Depends(_get_service),
):
    """Busca híbrida (vetorial + lexical) nos trechos indexados do usuário."""
    return await service.search(data.query, k=data.k, lead_id=data.lead_id)


@router.post("/reindex", response_model=ReindexResponse)
async def reindex(service: RagService = Depends(_get_service)):
    """Indexa todos os leads do usuário (primeira carga / backfill)."""
    return await service.reindex_all()
