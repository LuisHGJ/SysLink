"""Schemas do assistente conversacional (chat + confirmação de ação)."""
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ChatTurn(BaseModel):
    """Uma mensagem do histórico enviada pelo cliente."""

    model_config = ConfigDict(extra="forbid")

    role: Literal["user", "assistant"]
    content: str = Field(..., min_length=1, max_length=4000)


class ChatRequest(BaseModel):
    """Pergunta ao assistente, opcionalmente retomando uma thread."""

    model_config = ConfigDict(extra="forbid")

    # Com `thread_id`, o servidor usa o histórico do banco e `mensagens`
    # só precisa trazer a pergunta nova.
    mensagens: list[ChatTurn] | None = Field(None, max_length=20)
    lead_id: int | None = Field(None, ge=1)
    thread_id: int | None = Field(None, ge=1)

    @model_validator(mode="after")
    def _precisa_de_entrada(self) -> "ChatRequest":
        if not self.mensagens:
            raise ValueError("Envie ao menos uma mensagem.")
        if self.mensagens[-1].role != "user":
            raise ValueError("A última mensagem deve ser a sua pergunta.")
        return self


class ToolTrace(BaseModel):
    """O que o assistente consultou para responder (transparência na UI)."""

    nome: str
    argumentos: dict = Field(default_factory=dict)
    resultado_resumo: str = ""
    duracao_ms: int = 0
    ok: bool = True


class Citation(BaseModel):
    """Lead citado na resposta — vira chip clicável na tela."""

    lead_id: int
    nome: str
    tipo: Literal["lead", "conversa"] = "lead"


class PendingAction(BaseModel):
    """Proposta de alteração aguardando confirmação do usuário."""

    acao_id: int
    lead_id: int
    antes: dict
    depois: dict
    expira_em: datetime


class ChatResponse(BaseModel):
    resposta: str
    ferramentas: list[ToolTrace] = Field(default_factory=list)
    citacoes: list[Citation] = Field(default_factory=list)
    call_ids: list[int] = Field(default_factory=list)
    thread_id: int
    acao_pendente: PendingAction | None = None
    # "hibrido" (vetorial + lexical) ou "lexical" (sem provedor de embedding).
    modo: Literal["hibrido", "lexical"] = "lexical"


class ThreadSummary(BaseModel):
    id: int
    titulo: str
    total: int
    atualizado_em: datetime | None = None


class StoredTurn(BaseModel):
    id: int
    role: Literal["user", "assistant"]
    content: str
    ferramentas: list[ToolTrace] | None = None
    citacoes: list[Citation] | None = None
    call_id: int | None = None
    # Voto já dado pelo usuário ("up"/"down"); None = não avaliada.
    rating: str | None = None
    criado_em: datetime | None = None


class ActionResponse(BaseModel):
    acao_id: int
    status: Literal["confirmada", "descartada"]
    lead_id: int
    lead: dict | None = None
