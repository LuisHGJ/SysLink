"""Schemas Pydantic das configurações do usuário (tela de abordagem)."""
from pydantic import BaseModel, ConfigDict, Field


class SettingsUpdate(BaseModel):
    """Atualização parcial: só os campos enviados são alterados.

    `null` limpa o campo (ex.: apagar o preço volta a "não configurado").
    """
    model_config = ConfigDict(extra="forbid")

    preco: float | None = Field(None, ge=0, le=1_000_000)
    nome_vendedor: str | None = Field(None, max_length=255)
    empresa: str | None = Field(None, max_length=255)
    tom_voz: str | None = Field(None, max_length=500)


class SettingsResponse(BaseModel):
    preco: float | None
    nome_vendedor: str | None
    empresa: str | None
    tom_voz: str | None
    model_config = ConfigDict(from_attributes=True)
