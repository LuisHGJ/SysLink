"""Rotas de configurações do usuário (tela de abordagem)."""
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies.auth import get_current_user
from app.dependencies.rate_limit import rate_limit_user
from app.models.user_model import User
from app.repositories.settings_repository import SettingsRepository
from app.schemas.settings_schema import SettingsResponse, SettingsUpdate
from app.services.settings_service import SettingsService

router = APIRouter(
    prefix="/api/v1/settings",
    tags=["settings"],
    dependencies=[Depends(rate_limit_user)],
)


def _get_service(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> SettingsService:
    # Configurações são por usuário → repositório sempre recebe o user_id.
    return SettingsService(SettingsRepository(db, user.id))


@router.get("", response_model=SettingsResponse)
def get_settings(service: SettingsService = Depends(_get_service)):
    """Retorna as configurações do usuário (nulas se nunca configuradas)."""
    return service.get_settings()


@router.put("", response_model=SettingsResponse)
def update_settings(
    data: SettingsUpdate,
    service: SettingsService = Depends(_get_service),
):
    """Atualiza parcialmente as configurações (null limpa o campo)."""
    return service.update_settings(data)
