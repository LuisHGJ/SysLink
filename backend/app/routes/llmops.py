"""Rotas do painel LLMOps — custo, latência, erros e guardrails da IA.

Somente leitura e sempre escopado por `user_id`: o painel mostra a IA do
usuário autenticado, nunca a de outro. A tela `/llmops` consome estes
três endpoints.
"""
from typing import Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies.auth import get_current_user
from app.dependencies.rate_limit import rate_limit_user
from app.models.user_model import User
from app.repositories.cost_repository import CostRepository
from app.repositories.feedback_repository import FeedbackRepository
from app.repositories.llmops_repository import LlmopsRepository
from app.repositories.security_repository import SecurityRepository
from app.schemas.llmops_schema import (
    FeedbackRequest,
    FeedbackResponse,
    LlmopsAlerts,
    LlmopsCallsPage,
    LlmopsCosts,
    LlmopsGuardrails,
    LlmopsOverview,
    LlmopsQuality,
    TimeseriesPoint,
)
from app.services.budget_service import BudgetService
from app.services.llmops_service import LlmopsService

router = APIRouter(
    prefix="/api/v1/llmops",
    tags=["llmops"],
    dependencies=[Depends(rate_limit_user)],
)

# Mesmos rótulos do seletor de período da tela.
RangeKey = Literal["24h", "7d", "30d"]
BucketKey = Literal["hour", "day"]


def _get_service(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> LlmopsService:
    # O repositório já nasce escopado pelo usuário autenticado.
    custos = CostRepository(db, user.id)
    return LlmopsService(
        LlmopsRepository(db, user.id),
        cost_repo=custos,
        budget=BudgetService(custos),
        feedback_repo=FeedbackRepository(db, user.id),
        security_repo=SecurityRepository(db, user.id),
    )


@router.get("/overview", response_model=LlmopsOverview)
def overview(
    periodo: RangeKey = Query("24h", alias="range"),
    service: LlmopsService = Depends(_get_service),
):
    """Chamadas, custo, latência, erro, guardrail e breakdowns do período."""
    return service.overview(periodo)


@router.get("/timeseries", response_model=list[TimeseriesPoint])
def timeseries(
    periodo: RangeKey = Query("24h", alias="range"),
    bucket: BucketKey = Query("hour"),
    service: LlmopsService = Depends(_get_service),
):
    """Série por hora ou por dia, com os buckets vazios zerados."""
    return service.timeseries(periodo, bucket)


@router.get("/costs", response_model=LlmopsCosts)
def costs(
    periodo: RangeKey = Query("24h", alias="range"),
    service: LlmopsService = Depends(_get_service),
):
    """Gasto do período (LLM + Apify/Tavily) e o teto diário do usuário."""
    return service.costs(periodo)


@router.get("/quality", response_model=LlmopsQuality)
def quality(
    periodo: RangeKey = Query("24h", alias="range"),
    service: LlmopsService = Depends(_get_service),
):
    """Aprovação humana (👍/👎) do período, por versão do prompt."""
    return service.quality(periodo)


@router.get("/guardrails", response_model=LlmopsGuardrails)
def guardrails(
    periodo: RangeKey = Query("24h", alias="range"),
    service: LlmopsService = Depends(_get_service),
):
    """Guardrails da IA (preço/schema/retry) + eventos de segurança do período."""
    return service.guardrails(periodo)


@router.get("/alerts", response_model=LlmopsAlerts)
def alerts(
    periodo: RangeKey = Query("24h", alias="range"),
    service: LlmopsService = Depends(_get_service),
):
    """Alertas derivados das métricas (teto, erro, guardrail, abuso)."""
    return service.alerts(periodo)


@router.post("/feedback", response_model=FeedbackResponse, status_code=201)
def submit_feedback(
    payload: FeedbackRequest,
    service: LlmopsService = Depends(_get_service),
):
    """Avalia uma resposta do copiloto (reenviar troca o voto, não duplica)."""
    return service.feedback(payload)


@router.get("/calls", response_model=LlmopsCallsPage)
def calls(
    periodo: RangeKey = Query("24h", alias="range"),
    feature: str | None = Query(None, max_length=20),
    status: str | None = Query(None, max_length=20),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    service: LlmopsService = Depends(_get_service),
):
    """Lista paginada de chamadas (mais recentes primeiro)."""
    return service.calls(
        periodo,
        feature=feature or None,
        status=status or None,
        page=page,
        page_size=page_size,
    )
