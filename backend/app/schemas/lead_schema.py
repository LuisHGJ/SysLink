"""Schemas Pydantic para leads — validação de entrada/saída."""
from enum import Enum
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

# Teto por item e por lista: sem ele, `arquivos` aceita payloads gigantes
# (DoS de memória/banco) e strings sem limite.


class StatusEnum(str, Enum):
    nao_contatado = "Não contatado"
    aguardando_resposta = "Aguardando resposta"
    negociando = "Negociando"
    negado = "Negado"
    fechado = "Fechado"
    em_desenvolvimento = "Em desenvolvimento"
    finalizado = "Finalizado"


class DificuldadeEnum(str, Enum):
    facil = "Fácil"
    medio = "Médio"
    dificil = "Difícil"


class ProdutoEnum(str, Enum):
    portfolio = "Portfólio"
    pagina_venda = "Página de vendas"
    sistema = "Sistema"
    link_tree = "Link Tree"


class LeadBase(BaseModel):
    nome: str = Field(..., min_length=1, max_length=255)
    empresa: str | None = Field(None, max_length=255)
    contato: str | None = Field(None, max_length=255)
    instagram: str | None = Field(None, max_length=255)
    produto: ProdutoEnum
    dificuldade: DificuldadeEnum
    status: StatusEnum = StatusEnum.nao_contatado
    motivo_perda: str | None = Field(None, max_length=2000)
    ultimo_contato: str | None = Field(None, max_length=30)
    arquivos: list[Annotated[str, Field(max_length=500)]] = Field(
        default_factory=list, max_length=50
    )


class LeadCreate(LeadBase):
    model_config = ConfigDict(extra="forbid")


class LeadUpdate(LeadBase):
    model_config = ConfigDict(extra="forbid")


class LeadPatch(BaseModel):
    """Atualização parcial — apenas campos informados são alterados."""
    model_config = ConfigDict(extra="forbid")

    nome: str | None = Field(None, min_length=1, max_length=255)
    empresa: str | None = Field(None, max_length=255)
    contato: str | None = Field(None, max_length=255)
    instagram: str | None = Field(None, max_length=255)
    produto: ProdutoEnum | None = None
    dificuldade: DificuldadeEnum | None = None
    status: StatusEnum | None = None
    motivo_perda: str | None = Field(None, max_length=2000)
    ultimo_contato: str | None = Field(None, max_length=30)
    arquivos: list[Annotated[str, Field(max_length=500)]] | None = Field(
        None, max_length=50
    )


class LeadResponse(LeadBase):
    id: int
    model_config = ConfigDict(from_attributes=True)
