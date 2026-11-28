"""Service das configurações do usuário — lógica de negócio."""
from app.repositories.settings_repository import SettingsRepository
from app.schemas.settings_schema import SettingsResponse, SettingsUpdate


def _normalize(value: str | None) -> str | None:
    """String vazia vira None (campo apagado no formulário = sem valor)."""
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


class SettingsService:
    def __init__(self, repo: SettingsRepository):
        self.repo = repo

    def get_settings(self) -> SettingsResponse:
        row = self.repo.get()
        if row is None:
            # Nunca configurado → campos nulos (a IA não cita preço).
            return SettingsResponse(
                preco=None,
                nome_vendedor=None,
                empresa=None,
                tom_voz=None,
            )
        return SettingsResponse.model_validate(row)

    def update_settings(self, data: SettingsUpdate) -> SettingsResponse:
        payload = data.model_dump(exclude_unset=True)
        for field in ("nome_vendedor", "empresa", "tom_voz"):
            if field in payload:
                payload[field] = _normalize(payload[field])
        row = self.repo.save(payload)
        return SettingsResponse.model_validate(row)
