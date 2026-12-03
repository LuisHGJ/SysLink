"""Ferramentas (function calling) do assistente conversacional.

Cada ferramenta é um contrato de três partes: nome, descrição para o modelo
e schema Pydantic dos argumentos (o JSON Schema vai no payload). O executor
recebe os repositórios já escopados por `user_id` — o modelo nunca escolhe
de quem são os dados.

Regra de ouro: **toda saída é compacta e truncada**. Uma ferramenta que
devolve 200 leads queima o contexto (e o limite de 8K tokens/min do
provedor) sem melhorar a resposta.
"""
import json
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from app.exceptions import BusinessLogicError
from app.logging_config import get_logger
from app.repositories.assistant_repository import AssistantRepository
from app.repositories.lead_repository import LeadRepository
from app.repositories.message_repository import MessageRepository
from app.services.rag_service import RagService

logger = get_logger(__name__)

# Tetos de saída (caracteres/linhas) — o modelo lê, não precisa de tudo.
_TRECHO_MAX = 600
_LISTA_MAX = 20
_CITACOES_MAX = 10

Status = Literal[
    "Não contatado",
    "Aguardando resposta",
    "Negociando",
    "Negado",
    "Fechado",
    "Em desenvolvimento",
    "Finalizado",
]
Produto = Literal["Portfólio", "Página de vendas", "Sistema", "Link Tree"]
Dificuldade = Literal["Fácil", "Médio", "Difícil"]


# ── Argumentos ────────────────────────────────────────────────────
class BuscarLeadsArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    produto: Produto | None = None
    status: Status | None = None
    status_excluir: list[Status] | None = Field(
        None, max_length=7, description="Status a EXCLUIR do resultado."
    )
    dificuldade: Dificuldade | None = None
    termo: str | None = Field(
        None, max_length=120, description="Trecho de nome, empresa ou @."
    )
    limite: int = Field(10, ge=1, le=_LISTA_MAX)


class ObterLeadArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lead_id: int | None = Field(None, ge=1)
    nome: str | None = Field(None, max_length=120)
    instagram: str | None = Field(None, max_length=255)

    @model_validator(mode="after")
    def _um_criterio(self) -> "ObterLeadArgs":
        if not any((self.lead_id, self.nome, self.instagram)):
            raise ValueError("Informe lead_id, nome ou instagram.")
        return self


class ListarConversasArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    limite: int = Field(10, ge=1, le=_LISTA_MAX)


class LerConversaArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lead_id: int = Field(..., ge=1)
    max_mensagens: int = Field(30, ge=5, le=60)


class AbrirFunilArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    agrupar_por: Literal["status", "produto", "dificuldade"] = "status"


class BuscarConhecimentoArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    consulta: str = Field(..., min_length=2, max_length=300)
    k: int = Field(5, ge=1, le=8)
    lead_id: int | None = Field(None, ge=1)


class ProporAlteracaoArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lead_id: int = Field(..., ge=1)
    status: Status | None = None
    motivo_perda: str | None = Field(None, max_length=2000)
    ultimo_contato: str | None = Field(None, max_length=30)

    @model_validator(mode="after")
    def _um_campo(self) -> "ProporAlteracaoArgs":
        if not any((self.status, self.motivo_perda, self.ultimo_contato)):
            raise ValueError(
                "Informe ao menos um campo: status, motivo_perda ou ultimo_contato."
            )
        return self


# nome → (descrição para o modelo, schema, método executor)
TOOLS: dict[str, tuple[str, type[BaseModel], str]] = {
    "buscar_leads": (
        "Lista leads do CRM com filtros de produto, status, dificuldade e "
        "termo (nome, empresa ou @). Use status_excluir=[\"Fechado\", "
        "\"Finalizado\"] para 'não fecharam'. Devolve total e até 20 leads.",
        BuscarLeadsArgs,
        "_buscar_leads",
    ),
    "obter_lead": (
        "Ficha completa de UM lead, por id, nome ou @ do Instagram. Use antes "
        "de falar de um lead específico quando não souber o id.",
        ObterLeadArgs,
        "_obter_lead",
    ),
    "listar_conversas": (
        "Lista os leads que têm histórico de conversa, do mais recente para o "
        "mais antigo, com quantidade de mensagens e última atividade.",
        ListarConversasArgs,
        "_listar_conversas",
    ),
    "ler_conversa": (
        "Lê o histórico de mensagens trocadas com um lead (as mais recentes). "
        "Use para resumir a conversa ou entender o que foi tratado.",
        LerConversaArgs,
        "_ler_conversa",
    ),
    "abrir_funil": (
        "Contagens do funil: total de leads, distribuição por status, produto "
        "ou dificuldade, e os motivos de perda mais frequentes.",
        AbrirFunilArgs,
        "_abrir_funil",
    ),
    "buscar_conhecimento": (
        "Busca semântica (RAG) nos trechos de fichas e conversas da base. Use "
        "para perguntas abertas ('o que foi tratado com X', 'objeções de "
        "preço'). Devolve trechos com lead e score.",
        BuscarConhecimentoArgs,
        "_buscar_conhecimento",
    ),
    "propor_alteracao_lead": (
        "PROPÕE uma alteração em um lead (status, motivo da perda ou último "
        "contato). Não altera nada: cria uma proposta que o usuário confirma "
        "na tela. Use sempre que a pergunta pedir para mudar/atualizar algo.",
        ProporAlteracaoArgs,
        "_propor_alteracao_lead",
    ),
}


def _trunc(texto: str | None, limite: int = _TRECHO_MAX) -> str:
    texto = (texto or "").strip()
    return texto if len(texto) <= limite else texto[: limite - 1].rstrip() + "…"


def _citacao(lead_id: int, nome: str, tipo: str = "lead") -> dict:
    return {"lead_id": int(lead_id), "nome": nome or f"Lead {lead_id}", "tipo": tipo}


def _erros_de_validacao(exc: ValidationError) -> list[str]:
    """Mensagens curtas por campo, no formato que o modelo entende."""
    saida = []
    for erro in exc.errors():
        campo = ".".join(str(p) for p in erro.get("loc", ())) or "argumentos"
        saida.append(f"{campo}: {erro.get('msg', 'inválido')}")
    return saida[:8]


class ToolRegistry:
    """Executa ferramentas com validação e tradução de erro para o modelo."""

    def __init__(
        self,
        lead_repo: LeadRepository,
        message_repo: MessageRepository,
        rag: RagService,
        actions: AssistantRepository,
    ):
        self.lead_repo = lead_repo
        self.message_repo = message_repo
        self.rag = rag
        self.actions = actions
        # Preenchido pelo serviço a cada turno: liga a proposta ao `ai_calls`.
        self.call_id: int | None = None

    def specs(self) -> list[dict]:
        """Ferramentas no formato OpenAI (`tools` do payload)."""
        return [
            {
                "type": "function",
                "function": {
                    "name": nome,
                    "description": descricao,
                    "parameters": schema.model_json_schema(),
                },
            }
            for nome, (descricao, schema, _) in TOOLS.items()
        ]

    async def execute(
        self, nome: str, argumentos: dict | None
    ) -> tuple[dict, str, bool]:
        """Devolve (payload, resumo para a UI, ok).

        Nenhuma exceção de negócio escapa: vira `{"erro": ...}` no resultado
        da ferramenta, e o modelo decide como contar isso ao usuário.
        """
        spec = TOOLS.get(nome)
        if spec is None:
            return {"erro": f"Ferramenta desconhecida: {nome}"}, "desconhecida", False
        _, schema, metodo = spec
        try:
            args = schema.model_validate(argumentos or {})
        except ValidationError as exc:
            return (
                {
                    "erro": "Argumentos inválidos.",
                    "detalhes": _erros_de_validacao(exc),
                },
                "argumentos inválidos",
                False,
            )
        try:
            payload, resumo = await getattr(self, metodo)(args)
            return payload, resumo, True
        except BusinessLogicError as exc:
            return {"erro": exc.detail}, "erro", False
        except Exception as exc:  # noqa: BLE001 — ferramenta não derruba o chat
            logger.warning("assistant_tool_failed", tool=nome, error=str(exc))
            return {"erro": "Não foi possível consultar essa informação."}, "erro", False

    # ── Leitura ─────────────────────────────────────────────────────
    async def _buscar_leads(self, a: BuscarLeadsArgs) -> tuple[dict, str]:
        leads, total = self.lead_repo.search(
            produto=a.produto,
            status=a.status,
            status_excluir=a.status_excluir,
            dificuldade=a.dificuldade,
            termo=a.termo,
            limite=a.limite,
        )
        itens = [
            {
                "id": lead.id,
                "nome": lead.nome,
                "empresa": lead.empresa,
                "instagram": lead.instagram,
                "produto": lead.produto,
                "status": lead.status,
                "dificuldade": lead.dificuldade,
                "ultimo_contato": lead.ultimo_contato,
            }
            for lead in leads
        ]
        return (
            {
                "total": total,
                "mostrando": len(itens),
                "leads": itens,
                "citacoes": [
                    _citacao(lead.id, lead.nome) for lead in leads[:_CITACOES_MAX]
                ],
            },
            f"{len(itens)} de {total} leads",
        )

    async def _obter_lead(self, a: ObterLeadArgs) -> tuple[dict, str]:
        lead = None
        if a.lead_id is not None:
            lead = self.lead_repo.get_by_id(a.lead_id)
        elif a.nome:
            encontrados, _ = self.lead_repo.search(termo=a.nome, limite=1)
            lead = encontrados[0] if encontrados else None
        elif a.instagram:
            lead = self.lead_repo.find_by_instagram(a.instagram.lstrip("@"))
        if lead is None:
            raise BusinessLogicError("Lead não encontrado na sua base.")
        total_conversa = len(self.message_repo.by_lead(lead.id))
        return (
            {
                "id": lead.id,
                "nome": lead.nome,
                "empresa": lead.empresa,
                "contato": lead.contato,
                "instagram": lead.instagram,
                "produto": lead.produto,
                "dificuldade": lead.dificuldade,
                "status": lead.status,
                "motivo_perda": _trunc(lead.motivo_perda),
                "ultimo_contato": lead.ultimo_contato,
                "mensagens_no_historico": total_conversa,
                "citacoes": [_citacao(lead.id, lead.nome, "conversa" if total_conversa else "lead")],
            },
            lead.nome,
        )

    async def _listar_conversas(self, a: ListarConversasArgs) -> tuple[dict, str]:
        rows = self.message_repo.conversations()[: a.limite]
        itens = [
            {
                "lead_id": row["lead_id"],
                "nome": row["nome"],
                "empresa": row["empresa"],
                "status": row["status"],
                "produto": row["produto"],
                "total_mensagens": row["total"],
                "ultima_em": row["ultima_em"].isoformat() if row["ultima_em"] else None,
            }
            for row in rows
        ]
        return (
            {
                "total": len(itens),
                "conversas": itens,
                "citacoes": [
                    _citacao(row["lead_id"], row["nome"], "conversa")
                    for row in rows[:_CITACOES_MAX]
                ],
            },
            f"{len(itens)} conversas",
        )

    async def _ler_conversa(self, a: LerConversaArgs) -> tuple[dict, str]:
        lead = self.lead_repo.get_by_id(a.lead_id)
        if lead is None:
            raise BusinessLogicError("Lead não encontrado na sua base.")
        mensagens = self.message_repo.transcript(a.lead_id, a.max_mensagens)
        if not mensagens:
            raise BusinessLogicError(
                f"Não há conversa registrada com {lead.nome}."
            )
        itens = [
            {"autor": m.autor, "texto": _trunc(m.texto)}
            for m in mensagens
        ]
        return (
            {
                "lead_id": lead.id,
                "nome": lead.nome,
                "total": len(itens),
                "mensagens": itens,
                "citacoes": [_citacao(lead.id, lead.nome, "conversa")],
            },
            f"{len(itens)} mensagens",
        )

    async def _abrir_funil(self, a: AbrirFunilArgs) -> tuple[dict, str]:
        grupos = self.lead_repo.funnel(a.agrupar_por)
        return (
            {
                "total_leads": self.lead_repo.count(),
                "agrupado_por": a.agrupar_por,
                "grupos": grupos,
                "motivos_perda": self.lead_repo.loss_reasons(5),
            },
            f"{len(grupos)} grupos",
        )

    async def _buscar_conhecimento(
        self, a: BuscarConhecimentoArgs
    ) -> tuple[dict, str]:
        data = await self.rag.search(a.consulta, k=a.k, lead_id=a.lead_id)
        trechos = [
            {
                "lead_id": hit["lead_id"],
                "nome": hit["nome"],
                "source": hit["source"],
                "trecho": _trunc(hit["content"]),
                "score": round(hit["score"], 4),
            }
            for hit in data["results"]
        ]
        return (
            {
                "modo": data["modo"],
                "trechos": trechos,
                "citacoes": [
                    _citacao(
                        hit["lead_id"],
                        hit["nome"] or f"Lead {hit['lead_id']}",
                        "conversa" if hit["source"] == "conversa" else "lead",
                    )
                    for hit in data["results"]
                    if hit["lead_id"]
                ][:_CITACOES_MAX],
            },
            f"{len(trechos)} trechos",
        )

    # ── Escrita (proposta) ──────────────────────────────────────────
    async def _propor_alteracao_lead(
        self, a: ProporAlteracaoArgs
    ) -> tuple[dict, str]:
        campos = a.model_dump(mode="json", exclude_none=True)
        campos.pop("lead_id", None)
        if not campos:
            raise BusinessLogicError("Nenhum campo para alterar.")
        lead = self.lead_repo.get_by_id(a.lead_id)
        if lead is None:
            raise BusinessLogicError("Lead não encontrado na sua base.")
        antes = {campo: getattr(lead, campo) for campo in campos}
        if antes == campos:
            raise BusinessLogicError(
                "Nada a alterar: o lead já está com esses valores."
            )
        action = self.actions.create_action(
            lead_id=lead.id, antes=antes, depois=campos, call_id=self.call_id
        )
        pendente = {
            "acao_id": action.id,
            "lead_id": lead.id,
            "antes": antes,
            "depois": campos,
            "expira_em": action.expira_em.isoformat(),
        }
        resumo = ", ".join(f"{c}: {antes[c]} → {campos[c]}" for c in campos)
        return (
            {
                "acao_pendente": pendente,
                "observacao": (
                    "Proposta criada. Nada foi alterado: o usuário precisa "
                    "confirmar na tela."
                ),
                "citacoes": [_citacao(lead.id, lead.nome)],
            },
            _trunc(resumo, 120),
        )
