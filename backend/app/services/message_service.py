"""Service de mensagens de abordagem — copiloto de vendas do vendedor.

Três camadas de contexto, cada uma com a técnica certa:

1. **Script de vendas** (`prompts/abordagem.md`) — lido INTEIRO para o
   system prompt: é um documento único, pequeno e normativo (um produto,
   um script). Fatiar não traria ganho e criaria risco de chunk errado;
2. **Dados do vendedor** (nome, empresa, tom, preço) — vêm do banco
   (`user_settings`) e são INJETADOS como DADOS DO VENDEDOR. Dado
   estruturado exato se injeta; busca não garante valor atualizado;
3. **Base de leads** — RECUPERADA por RAG (`RagService`): a ficha do lead
   alvo vem fixada e os "casos semelhantes" vêm do retrieval híbrido a
   partir da fala atual do cliente. Antes isso era a ficha inteira sempre
   injetada; hoje o bloco é montado por busca, com fallback para a ficha
   direta se o índice estiver indisponível;
4. Um guardrail pós-geração compara TODO valor monetário da resposta
   com o preço configurado. Divergiu → 502 em vez de mensagem errada.

Arquitetura: Router → Service → Repository (sem SQL na rota).
"""
import json
import re
from functools import lru_cache
from pathlib import Path

import httpx

from app.config import settings
from app.exceptions import BusinessLogicError, ExternalServiceError, NotFoundError
from app.logging_config import get_logger
from app.repositories.lead_repository import LeadRepository
from app.repositories.message_repository import MessageRepository
from app.repositories.settings_repository import SettingsRepository
from app.schemas.message_schema import ReplyRequest, ReplyResponse
from app.services.excavator_service import get_http_client
from app.services.rag_service import RagService, ficha_text

logger = get_logger(__name__)

OPENROUTER_BASE = "https://openrouter.ai/api/v1"
# Geração de uma mensagem + raciocínio é curta; 60s cobre modelo lento.
REPLY_TIMEOUT_SECONDS = 60

# `Path(__file__)` sobe de app/services/ → app/prompts/abordagem.md
_PROMPT_PATH = Path(__file__).resolve().parent.parent / "prompts" / "abordagem.md"

# "R$ 97", "R$ 1.200,00", "97,00 reais" → número para comparar com o preço.
_PRICE_PATTERNS = (
    re.compile(r"R\$\s*(\d{1,3}(?:\.\d{3})+(?:,\d{1,2})?|\d+(?:,\d{1,2})?)"),
    re.compile(
        r"(\d{1,3}(?:\.\d{3})+(?:,\d{1,2})?|\d+(?:,\d{1,2})?)\s*reais\b",
        re.IGNORECASE,
    ),
)


@lru_cache(maxsize=1)
def _load_context() -> str:
    """Contexto de vendas completo em memória (arquivo versionado no repo)."""
    return _PROMPT_PATH.read_text(encoding="utf-8")


def _format_price(value) -> str:
    """97.0 → 'R$ 97,00' (formato pt-BR, ponto de milhar e vírgula decimal)."""
    br = f"{value:,.2f}"
    return f"R$ {br.replace(',', 'X').replace('.', ',').replace('X', '.')}"


def _to_number(raw: str) -> float:
    """'1.200,00' → 1200.0 (padrão brasileiro)."""
    return float(raw.replace(".", "").replace(",", "."))


def extract_prices(text: str) -> list[float]:
    """Todo valor monetário citado no texto (vazio se não citar nenhum)."""
    found: list[float] = []
    for pattern in _PRICE_PATTERNS:
        found.extend(_to_number(match) for match in pattern.findall(text))
    return found


def assert_prices_ok(text: str, expected: float | None) -> None:
    """Guardrail determinístico: valores citados batem com o configurado.

    Sem preço configurado, QUALQUER valor citado é alucinação. Qualquer
    divergência vira ExternalServiceError (→ 502 com mensagem segura).
    """
    for value in extract_prices(text):
        if expected is None or abs(value - expected) >= 0.005:
            raise ExternalServiceError(
                "A IA citou um valor diferente do preço configurado. "
                "Confira o preço em Configuração e gere a resposta novamente."
            )


def _parse_reply(content: str) -> tuple[str, str]:
    """Extrai (raciocinio, mensagem) do JSON devolvido pelo modelo.

    O modelo pode devolver:
    - JSON puro: {"raciocinio": "...", "mensagem": "..."}
    - JSON cercado por ```json ... ``` ou ```
    - Estrutura aninhada onde os campos podem vir em diferentes locais
    O parser tenta extrair os campos de forma flexível; se não conseguir,
    lança ExternalServiceError — o chamador decide entre retry e fallback.
    """
    import json as _json

    cleaned = re.sub(r"```(?:json)?\s*", "", content)
    cleaned = re.sub(r"```\s*$", "", cleaned.strip())
    cleaned = cleaned.strip()

    # Tenta achar um objeto JSON dentro do texto
    obj = None
    match = re.search(r"\{.*\}", cleaned, re.DOTALL)
    if match:
        try:
            obj = _json.loads(match.group())
        except json.JSONDecodeError:
            obj = None

    # Se não achou JSON direto, tenta achar bloco { ... } balanceado
    if obj is None:
        start = cleaned.find("{")
        if start >= 0:
            depth = 0
            end = start
            for i in range(start, len(cleaned)):
                if cleaned[i] == "{":
                    depth += 1
                elif cleaned[i] == "}":
                    depth -= 1
                    if depth == 0:
                        end = i + 1
                        break
            candidate = cleaned[start:end]
            try:
                obj = _json.loads(candidate)
            except json.JSONDecodeError:
                obj = None

    if not isinstance(obj, dict):
        raise ExternalServiceError(
            "A IA retornou uma resposta em formato inválido. Gere novamente."
        )

    # Extrai raciocinio — tenta várias chaves possíveis
    raciocinio = None
    for key in ("raciocinio", "raciocínio", "pensamento", "thinking", "analysis", "reflexao"):
        if key in obj and isinstance(obj[key], str) and obj[key].strip():
            raciocinio = obj[key].strip()
            break

    # Extrai mensagem — tenta várias chaves possíveis
    mensagem = None
    for key in ("mensagem", "resposta", "resposta", "texto", "conteudo", "content", "reply"):
        if key in obj and isinstance(obj[key], str) and obj[key].strip():
            mensagem = obj[key].strip()
            break

    # Fallback: se restou só um valor de string no objeto, usa-o como mensagem
    if raciocinio is None and isinstance(obj, dict):
        for v in obj.values():
            if isinstance(v, str) and v.strip() and len(v.strip()) > 10:
                mensagem = v.strip()
                break

    # Se ainda assim não achou mensagem, falha
    if not isinstance(mensagem, str) or not mensagem.strip() or len(mensagem) > 4000:
        raise ExternalServiceError(
            "A IA retornou uma resposta em formato inválido. Gere novamente."
        )

    # Garante que raciocínio seja string válida (pode ser vazio, mas não nulo)
    if raciocinio is None:
        raciocinio = ""

    return raciocinio, mensagem.strip()


# Lembrete acrescentado ao system prompt quando a 1ª tentativa não vem em JSON.
_FORMAT_REMINDER = (
    "\n\nLEMBRETE: a sua resposta anterior NÃO estava no formato pedido. "
    'Responda SOMENTE com o objeto JSON no formato exato: '
    '{"raciocinio": "...", "mensagem": "..."} — sem markdown, sem texto fora '
    "do objeto e sem prosa."
)


def _prose_fallback(content: str) -> tuple[str, str]:
    """Se o modelo devolver prosa pura mesmo após o retry, aceita como mensagem.

    Só vale prosa que NÃO parece um JSON tentado (não começa com ``{``) —
    JSON truncado jamais deve chegar ao vendedor como se fosse fala pronta.
    O guardrail de preço continua valendo: ele roda depois, em cima do
    resultado.
    """
    text = content.strip()
    if not text or text.startswith("{") or len(text) > 4000:
        raise ExternalServiceError(
            "A IA retornou uma resposta em formato inválido. Gere novamente."
        )
    return "", text


def render_lead_block(lead) -> str:
    """Ficha do lead alvo — FALLBACK quando o índice do RAG não responde.

    `None` → string vazia (conversa avulsa). O caminho normal monta este
    mesmo bloco a partir do chunk recuperado (`RagService`,
    `build_context_block`); esta função garante o comportamento antigo se
    o banco de chunks falhar. Os dados vêm do ESCOPO do usuário (o
    repository filtra por `user_id`): lead alheio é 404 antes do contexto.
    """
    if lead is None:
        return ""
    return (
        "\n\n## DADOS DO LEAD (com quem você vai falar)\n\n"
        + ficha_text(lead)
        + "\n\nUse estes dados para personalizar a mensagem (trate pelo nome e "
        "ligue a solução ao produto indicado acima). "
        "NÃO invente dados sobre o lead que não estejam aqui."
    )


def render_system_prompt(
    nome: str | None,
    empresa: str | None,
    tom: str | None,
    preco: float | None,
    lead=None,
    lead_block: str | None = None,
) -> str:
    """Contexto completo + dados do vendedor + bloco de lead (se houver).

    `lead_block` é o contexto RECUPERADO por RAG (ficha + casos
    semelhantes). Sem ele, cai na ficha direta — o prompt nunca fica sem
    o contexto do lead por causa do índice.

    None em qualquer campo vira uma instrução explícita de não inventar —
    dado ausente nunca vira chute do modelo.
    """
    preco_texto = (
        "NÃO CONFIGURADO — não mencione nenhum valor, desconto ou parcela."
        if preco is None
        else _format_price(preco)
    )
    return (
        _load_context()
        + "\n\n## DADOS DO VENDEDOR\n\n"
        + f"- Nome: {nome or 'não informado'}\n"
        + f"- Empresa: {empresa or 'não informada'}\n"
        + f"- Tom de voz: {tom or 'padrão do documento de contexto'}\n"
        + f"- Preço do site de bio: {preco_texto}\n"
        + (lead_block if lead_block is not None else render_lead_block(lead))
        + "\n\nNa conversa, as mensagens do papel `user` são do CLIENTE e as do "
        "papel `assistant` são do VENDEDOR. Gere a próxima mensagem do VENDEDOR."
    )


class MessageService:
    def __init__(
        self,
        settings_repo: SettingsRepository,
        lead_repo: LeadRepository | None = None,
        message_repo: MessageRepository | None = None,
        rag: RagService | None = None,
    ):
        self.settings_repo = settings_repo
        self.lead_repo = lead_repo
        # Histórico é POR LEAD: sem lead não há conversa persistida
        # (o chat avulso continua vivendo só no estado da página).
        self.message_repo = message_repo
        # RAG monta o bloco do lead; None desliga o retrieval (testes
        # antigos e qualquer chamada que queira só a ficha).
        self.rag = rag

    async def reply(self, data: ReplyRequest) -> ReplyResponse:
        """Gera a próxima mensagem do vendedor para a fala atual do cliente."""
        last = data.mensagens[-1]
        if last.autor != "cliente" or not last.texto.strip():
            raise BusinessLogicError(
                "A última mensagem deve ser a do cliente (cole o que ele disse)."
            )

        # Ficha do lead (contexto da conversa) — só lead do usuário atual.
        lead = None
        if data.lead_id is not None:
            lead = self.lead_repo.get_by_id(data.lead_id) if self.lead_repo else None
            if lead is None:
                raise NotFoundError("Lead não encontrado")

        # Contexto do lead por RETRIEVAL: a consulta é a fala atual do
        # cliente (é ela que define o assunto). O bloco traz a ficha
        # fixada + casos semelhantes de outros leads. Falha do RAG cai
        # para a ficha direta — o copiloto não pode ficar sem contexto.
        lead_block: str | None = None
        if lead is not None and self.rag is not None:
            try:
                lead_block = await self.rag.build_context_block(
                    lead, consulta=last.texto
                )
            except Exception as exc:  # noqa: BLE001 — RAG é enriquecimento
                logger.warning("reply_rag_failed", error=str(exc))
                lead_block = None

        row = self.settings_repo.get()
        preco = float(row.preco) if row and row.preco is not None else None
        system = render_system_prompt(
            nome=row.nome_vendedor if row else None,
            empresa=row.empresa if row else None,
            tom=row.tom_voz if row else None,
            preco=preco,
            lead=lead,
            lead_block=lead_block,
        )
        transcript = [
            {
                "role": "user" if m.autor == "cliente" else "assistant",
                "content": m.texto.strip(),
            }
            for m in data.mensagens
        ]

        content = await self._chat(system, transcript)
        try:
            raciocinio, mensagem = _parse_reply(content)
        except ExternalServiceError:
            # O modelo às vezes ignora o formato e devolve prosa pura
            # (principalmente a partir da 2ª mensagem). Reenvia UMA vez
            # com lembrete explícito de formato antes de desistir.
            logger.warning(
                "reply_format_retry",
                tem_json=content.strip().startswith("{"),
                raw=content[:200],
            )
            content = await self._chat(system + _FORMAT_REMINDER, transcript)
            try:
                raciocinio, mensagem = _parse_reply(content)
            except ExternalServiceError:
                raciocinio, mensagem = _prose_fallback(content)

        # Guardrail nos DOIS campos: nem a mensagem e nem o raciocínio podem
        # sugerir valor fora do configurado (desconto "só na conversa" also vira erro).
        for campo, texto in (("mensagem", mensagem), ("raciocinio", raciocinio)):
            try:
                assert_prices_ok(texto, preco)
            except ExternalServiceError:
                logger.warning(
                    "reply_price_violation",
                    field=campo,
                    preco_configurado=preco,
                    citados=extract_prices(texto),
                )
                raise

        # Histórico: grava a fala do cliente + a sugestão gerada num ÚNICO
        # commit — é isso que faz a conversa reaparecer ao reabrir o lead.
        # Persistência é melhor-esforço: falha de banco não derruba a
        # resposta já pronta e validada.
        if data.lead_id is not None and self.message_repo is not None:
            try:
                self.message_repo.create_many(
                    [
                        {
                            "autor": "cliente",
                            "texto": last.texto.strip(),
                            "lead_id": data.lead_id,
                        },
                        {
                            "autor": "vendedor",
                            "texto": mensagem,
                            "raciocinio": raciocinio,
                            "lead_id": data.lead_id,
                        },
                    ]
                )
            except Exception as exc:  # noqa: BLE001 — histórico não pode quebrar o reply
                logger.warning("reply_history_persist_failed", error=str(exc))

        logger.info(
            "reply_generated",
            mensagens=len(data.mensagens),
            preco_configurado=preco is not None,
        )
        return ReplyResponse(raciocinio=raciocinio, mensagem=mensagem)

    async def _chat(self, system: str, messages: list[dict]) -> str:
        """Chama a OpenRouter e devolve o content bruto (isolado p/ teste)."""
        if not settings.openrouter_api_key:
            raise ExternalServiceError(
                "OPENROUTER_API_KEY não configurada no .env"
            )
        try:
            res = await get_http_client().post(
                f"{OPENROUTER_BASE}/chat/completions",
                headers={
                    "Authorization": f"Bearer {settings.openrouter_api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": settings.ai_chat_model,
                    "messages": [
                        {"role": "system", "content": system},
                        *messages,
                    ],
                    "temperature": 0.4,
                    "max_tokens": 1200,
                    "reasoning": {"enabled": False},
                },
                timeout=REPLY_TIMEOUT_SECONDS,
            )
        except httpx.TimeoutException:
            logger.warning("reply_openrouter_timeout")
            raise ExternalServiceError(
                "O serviço de IA demorou para responder. Tente novamente."
            ) from None
        except httpx.HTTPError as exc:
            logger.warning("reply_openrouter_network_failed", error=str(exc))
            raise ExternalServiceError(
                "Não foi possível conectar ao serviço de IA. "
                "Tente novamente."
            ) from None

        if res.status_code != 200:
            logger.warning(
                "reply_openrouter_failed",
                status=res.status_code,
                body=res.text[:300],
            )
            raise ExternalServiceError(
                "Não foi possível gerar a resposta agora. Tente novamente."
            )
        return res.json()["choices"][0]["message"]["content"] or ""
