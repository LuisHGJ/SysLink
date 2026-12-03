"""Service do assistente conversacional — loop de tool use sobre o CRM.

Fluxo de uma pergunta:

1. resolve a thread (histórico vem do BANCO, não do cliente);
2. monta o system prompt (`prompts/assistente.md` + ficha do lead em foco);
3. roda o loop: modelo → `tool_calls` → executa → devolve `role:"tool"` →
   modelo de novo, até ele responder sem ferramenta (ou `MAX_RODADAS`);
4. grava o turno (mensagem do usuário + resposta com rastro e citações).

A escrita nunca acontece aqui: `propor_alteracao_lead` cria uma proposta e
`confirm_action` aplica, só depois do clique do usuário.
"""
import json
import time
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path

from sqlalchemy.orm import Session

from app.config import settings
from app.exceptions import BusinessLogicError, ExternalServiceError, NotFoundError
from app.logging_config import get_logger
from app.repositories.ai_call_repository import AiCallRepository
from app.repositories.assistant_repository import AssistantRepository
from app.repositories.feedback_repository import FeedbackRepository
from app.repositories.lead_repository import LeadRepository
from app.repositories.message_repository import MessageRepository
from app.schemas.assistant_schema import (
    ActionResponse,
    ChatRequest,
    ChatResponse,
    Citation,
    PendingAction,
    StoredTurn,
    ThreadSummary,
    ToolTrace,
)
from app.schemas.lead_schema import LeadPatch
from app.services.assistant_tools import ToolRegistry
from app.services.llm_client import LLMClient, LLMError, LLMResult
from app.services.rag_service import RagService, ficha_text

logger = get_logger(__name__)

_PROMPT_PATH = Path(__file__).resolve().parent.parent / "prompts" / "assistente.md"

# Timeout por chamada: o assistente é consulta, não geração longa.
CHAT_TIMEOUT_SECONDS = 45
CHAT_MAX_TOKENS = 900

_CITACOES_MAX = 10


@lru_cache(maxsize=1)
def _load_prompt() -> str:
    return _PROMPT_PATH.read_text(encoding="utf-8")


@lru_cache(maxsize=1)
def assistant_prompt_version() -> str:
    """Hash curto do prompt — vai em `ai_calls.prompt_version`."""
    import hashlib

    return hashlib.sha256(_load_prompt().encode("utf-8")).hexdigest()[:12]


def render_system_prompt(lead=None) -> str:
    """Prompt do assistente + ficha do lead em foco (quando houver)."""
    partes = [_load_prompt()]
    if lead is not None:
        partes.append(
            "\n\n## LEAD EM FOCO\n\n"
            + ficha_text(lead)
            + "\n\nA pergunta atual é sobre este lead. Use as ferramentas para "
            "buscar a conversa e o histórico dele antes de responder."
        )
    return "".join(partes)


def _titulo_da_thread(pergunta: str) -> str:
    texto = " ".join(pergunta.split())
    return texto[:60] or "Nova conversa"


class AssistantService:
    def __init__(
        self,
        db: Session,
        user_id: int,
        lead_repo: LeadRepository,
        message_repo: MessageRepository,
        rag: RagService,
        ai_calls: AiCallRepository | None = None,
        repository: AssistantRepository | None = None,
        feedback: FeedbackRepository | None = None,
    ):
        self.db = db
        self.user_id = user_id
        self.lead_repo = lead_repo
        self.message_repo = message_repo
        self.rag = rag
        self.ai_calls = ai_calls or AiCallRepository(db, user_id)
        self.repository = repository or AssistantRepository(db, user_id)
        self.feedback = feedback or FeedbackRepository(db, user_id)
        self.tools = ToolRegistry(lead_repo, message_repo, rag, self.repository)

    # ── Chat ────────────────────────────────────────────────────────
    async def chat(self, data: ChatRequest) -> ChatResponse:
        lead = None
        if data.lead_id is not None:
            lead = self.lead_repo.get_by_id(data.lead_id)
            if lead is None:
                raise NotFoundError("Lead não encontrado")

        # A thread NÃO nasce aqui: enquanto a IA não responder, uma falha
        # (502 sem chave, timeout, provedor fora) deixaria uma conversa
        # vazia na lista. Ela só é criada depois da resposta pronta.
        thread, historico, titulo = self._prepare_thread(data)

        mensagens: list[dict] = [
            {"role": "system", "content": render_system_prompt(lead)},
            *historico,
        ]
        ferramentas: list[ToolTrace] = []
        citacoes: dict[tuple[int, str], Citation] = {}
        call_ids: list[int] = []
        acao_pendente: PendingAction | None = None
        resposta = ""

        for _ in range(max(1, settings.ai_assistant_max_rounds)):
            resultado = await self._chat(mensagens)
            if resultado.call_id is not None:
                call_ids.append(resultado.call_id)
            self.tools.call_id = resultado.call_id

            if not resultado.tool_calls:
                resposta = (resultado.content or "").strip()
                break

            mensagens.append(
                {
                    "role": "assistant",
                    "content": resultado.content or "",
                    "tool_calls": [
                        {
                            "id": chamada["id"],
                            "type": "function",
                            "function": {
                                "name": chamada["name"],
                                "arguments": chamada["raw"],
                            },
                        }
                        for chamada in resultado.tool_calls
                    ],
                }
            )

            for chamada in resultado.tool_calls:
                inicio = time.perf_counter()
                payload, resumo, ok = await self.tools.execute(
                    chamada["name"], chamada["arguments"]
                )
                ferramentas.append(
                    ToolTrace(
                        nome=chamada["name"],
                        argumentos=chamada["arguments"] if ok else {},
                        resultado_resumo=resumo,
                        duracao_ms=int((time.perf_counter() - inicio) * 1000),
                        ok=ok,
                    )
                )
                self._coletar_citacoes(payload, citacoes)
                if payload.get("acao_pendente"):
                    acao_pendente = PendingAction(**payload["acao_pendente"])
                mensagens.append(
                    {
                        "role": "tool",
                        "tool_call_id": chamada["id"],
                        "content": json.dumps(payload, ensure_ascii=False),
                    }
                )
        else:
            # Estourou as rodadas: resposta honesta com o que já foi apurado.
            resposta = (
                "Não consegui concluir a consulta em poucos passos. "
                "Tente ser mais específico (produto, status ou nome do lead)."
            )

        if not resposta:
            resposta = (
                "Não encontrei dados suficientes para responder. "
                "Tente citar o produto, o status ou o nome do lead."
            )

        if thread is None:
            thread = self.repository.create_thread(titulo)

        self._persistir(
            thread,
            historico,
            resposta,
            ferramentas,
            list(citacoes.values()),
            call_ids[-1] if call_ids else None,
        )

        logger.info(
            "assistant_chat",
            thread_id=thread.id,
            ferramentas=len(ferramentas),
            tem_acao=acao_pendente is not None,
        )
        return ChatResponse(
            resposta=resposta,
            ferramentas=ferramentas,
            citacoes=list(citacoes.values()),
            call_ids=call_ids,
            thread_id=thread.id,
            acao_pendente=acao_pendente,
            modo="hibrido" if self.rag.embedder.enabled else "lexical",
        )

    def _coletar_citacoes(
        self, payload: dict, destino: dict[tuple[int, str], Citation]
    ) -> None:
        for item in payload.get("citacoes") or []:
            try:
                citacao = Citation(**item)
            except (TypeError, ValueError):
                continue
            chave = (citacao.lead_id, citacao.tipo)
            if chave not in destino and len(destino) < _CITACOES_MAX:
                destino[chave] = citacao

    # ── Thread/histórico ────────────────────────────────────────────
    def _prepare_thread(
        self, data: ChatRequest
    ) -> tuple[object | None, list[dict], str]:
        """Resolve a thread, o histórico que vai ao modelo e o título.

        `thread` vem `None` quando a conversa ainda não existe: criar antes
        de falar com a IA deixaria thread vazia em caso de erro.
        """
        mensagens = data.mensagens or []
        pergunta = mensagens[-1].content.strip()

        if data.thread_id is not None:
            thread = self.repository.get_thread(data.thread_id)
            if thread is None:
                raise NotFoundError("Conversa não encontrada")
            historico = [
                {"role": msg.role, "content": msg.content}
                for msg in self.repository.messages(
                    thread.id, settings.assistant_history_messages
                )
            ]
            historico.append({"role": "user", "content": pergunta})
            return thread, historico, thread.titulo

        historico = [
            {"role": msg.role, "content": msg.content.strip()}
            for msg in mensagens
            if msg.content.strip()
        ]
        return None, historico, _titulo_da_thread(pergunta)

    def _persistir(
        self,
        thread,
        historico: list[dict],
        resposta: str,
        ferramentas: list[ToolTrace],
        citacoes: list[Citation],
        call_id: int | None,
    ) -> None:
        """Grava o turno. Falha de histórico não derruba a resposta pronta."""
        try:
            existentes = self.repository.messages(thread.id, 1)
            novas = historico if not existentes else historico[-1:]
            for msg in novas:
                self.repository.add_message(thread.id, msg["role"], msg["content"])
            self.repository.add_message(
                thread.id,
                "assistant",
                resposta,
                ferramentas=[item.model_dump() for item in ferramentas],
                citacoes=[item.model_dump() for item in citacoes],
                call_id=call_id,
            )
            self.repository.touch(thread)
        except Exception as exc:  # noqa: BLE001 — histórico é acessório
            logger.warning("assistant_history_persist_failed", error=str(exc))

    def list_threads(self, limite: int = 30) -> list[ThreadSummary]:
        return [ThreadSummary(**row) for row in self.repository.list_threads(limite)]

    def thread_messages(self, thread_id: int) -> list[StoredTurn]:
        thread = self.repository.get_thread(thread_id)
        if thread is None:
            raise NotFoundError("Conversa não encontrada")
        mensagens = self.repository.messages(thread_id, limite=200)
        votos = self.feedback.ratings_by_call(
            [msg.call_id for msg in mensagens if msg.call_id is not None]
        )
        return [
            StoredTurn(
                id=msg.id,
                role=msg.role,
                content=msg.content,
                ferramentas=[
                    ToolTrace(**item) for item in (msg.ferramentas or [])
                ] or None,
                citacoes=[Citation(**item) for item in (msg.citacoes or [])] or None,
                call_id=msg.call_id,
                # Voto já dado: sem isso o 👍/👎 desaparece ao reabrir.
                rating=votos.get(msg.call_id) if msg.call_id else None,
                criado_em=msg.criado_em,
            )
            for msg in mensagens
        ]

    def delete_thread(self, thread_id: int) -> None:
        if not self.repository.delete_thread(thread_id):
            raise NotFoundError("Conversa não encontrada")

    # ── Confirmação de escrita ──────────────────────────────────────
    async def confirm_action(self, action_id: int) -> ActionResponse:
        action = self.repository.get_action(action_id)
        if action is None:
            raise NotFoundError("Proposta não encontrada")
        if action.status != "pendente":
            raise BusinessLogicError(
                "Esta proposta já foi confirmada, descartada ou expirou."
            )
        if action.expira_em < datetime.now(UTC).replace(tzinfo=None):
            self.repository.set_action_status(action, "expirada")
            raise BusinessLogicError(
                "Esta proposta expirou. Peça a alteração novamente ao assistente."
            )

        lead = self.lead_repo.get_by_id(action.lead_id)
        if lead is None:
            raise NotFoundError("Lead não encontrado")

        # `LeadPatch` valida os enums de novo: a proposta pode ter sido
        # gravada antes de uma mudança de domínio.
        patch = LeadPatch(**action.depois)
        atualizado = self.lead_repo.patch(lead.id, patch)
        self.repository.set_action_status(action, "confirmada")
        logger.info("assistant_action_confirmed", acao_id=action.id, lead_id=lead.id)
        return ActionResponse(
            acao_id=action.id,
            status="confirmada",
            lead_id=lead.id,
            lead=(
                {
                    "id": atualizado.id,
                    "nome": atualizado.nome,
                    "status": atualizado.status,
                    "motivo_perda": atualizado.motivo_perda,
                    "ultimo_contato": atualizado.ultimo_contato,
                }
                if atualizado
                else None
            ),
        )

    async def cancel_action(self, action_id: int) -> ActionResponse:
        action = self.repository.get_action(action_id)
        if action is None:
            raise NotFoundError("Proposta não encontrada")
        if action.status != "pendente":
            raise BusinessLogicError("Esta proposta já foi resolvida.")
        self.repository.set_action_status(action, "descartada")
        return ActionResponse(
            acao_id=action.id, status="descartada", lead_id=action.lead_id
        )

    # ── Seam de teste / chamada de IA ───────────────────────────────
    async def _chat(self, mensagens: list[dict]) -> LLMResult:
        """Uma chamada ao modelo com as ferramentas (medida e registrada).

        Método isolado de propósito: é o seam que a suíte substitui sem rede.
        A chave ausente vira `LLMError("no_key")` dentro do cliente — uma
        fonte só para a mensagem e para a telemetria da falha.
        """
        try:
            return await LLMClient(self.ai_calls).chat(
                feature="assistente",
                messages=mensagens,
                model=settings.ai_assistant_model,
                temperature=0.2,
                max_tokens=CHAT_MAX_TOKENS,
                timeout=CHAT_TIMEOUT_SECONDS,
                extra_payload={
                    "tools": self.tools.specs(),
                    "tool_choice": "auto",
                    "parallel_tool_calls": True,
                    "reasoning": {"enabled": False},
                },
                prompt_version=assistant_prompt_version(),
                # O `provider` vem da base URL dentro do cliente.
                base_url=settings.ai_assistant_base_url,
                api_key=settings.assistant_api_key,
            )
        except LLMError as exc:
            raise ExternalServiceError(exc.safe_message) from None
