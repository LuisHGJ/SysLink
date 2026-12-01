"""Schemas Pydantic da geração de resposta de abordagem (copiloto)."""
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ChatMessage(BaseModel):
    """Uma troca da conversa: o que o cliente disse ou o que o vendedor enviou."""
    model_config = ConfigDict(extra="forbid")

    autor: Literal["cliente", "vendedor"]
    texto: str = Field(..., min_length=1, max_length=2000)


class ReplyRequest(BaseModel):
    """Histórico da conversa; a ÚLTIMA mensagem deve ser do cliente."""
    model_config = ConfigDict(extra="forbid")

    mensagens: list[ChatMessage] = Field(..., min_length=1, max_length=60)
    # Lead sendo abordado (vem do botão da tabela): a ficha dele entra no
    # system prompt. None = conversa avulsa, sem contexto de lead.
    lead_id: int | None = Field(None, ge=1)


class ReplyResponse(BaseModel):
    """Sugestão da IA: raciocínio (só para o vendedor) + mensagem a enviar."""
    raciocinio: str
    mensagem: str
    # Id da chamada em `ai_calls`: é o que liga o 👍/👎 da tela à chamada
    # exata (prompt/modelo/custo). None quando a telemetria não gravou.
    call_id: int | None = None


class SaveMessageRequest(BaseModel):
    """Mensagem avulsa do histórico (abertura automática da conversa).

    `lead_id` ancora a mensagem na conversa daquele lead — sem ele a
    mensagem não entra em nenhuma listagem (histórico é POR LEAD).
    """
    model_config = ConfigDict(extra="forbid")

    autor: Literal["cliente", "vendedor"]
    texto: str = Field(..., min_length=1, max_length=2000)
    lead_id: int | None = Field(None, ge=1)
    # Raciocínio da sugestão da IA (None para fala do cliente).
    raciocinio: str | None = Field(None, max_length=5000)
    # Chamada de IA que gerou a sugestão (None na abertura por script).
    call_id: int | None = Field(None, ge=1)


class StoredMessage(BaseModel):
    """Mensagem do histórico devolvida na leitura da conversa."""
    autor: Literal["cliente", "vendedor"]
    texto: str
    raciocinio: str | None = None
    # Sugestão gerada por IA: id da chamada (habilita 👍/👎 após reload).
    call_id: int | None = None
    # Voto já dado pelo usuário ("up"/"down"); None = não avaliada.
    rating: str | None = None


class ConversationSummary(BaseModel):
    """Resumo de uma conversa com histórico (painel de leads da Abordagem)."""
    lead_id: int
    nome: str
    empresa: str | None = None
    instagram: str | None = None
    produto: str
    status: str
    # Quantidade de mensagens trocadas e última atividade (ordenado por ela).
    total: int
    ultima_em: datetime | None = None
