"""Cliente único de IA — TODA chamada de LLM passa por aqui.

Por que um cliente só: hoje cada ponto de chamada (copiloto, classificação,
embeddings) monta o próprio `httpx.post`. Isso significa que medir custo,
latência e tokens exigiria repetir a mesma instrumentação em três lugares —
e o primeiro que esquecesse deixaria um buraco silencioso no painel.

Este módulo:
- mede latência e lê `usage` do corpo de resposta (a OpenRouter devolve
  `prompt_tokens`/`completion_tokens` em toda chamada);
- calcula o custo com a NOSSA tabela de preços (`llm_pricing`), nunca com
  o valor "reportado" pelo provedor;
- grava uma linha em `ai_calls` por chamada, com `request_id` e `user_id`
  (via `AiCallRepository`) — telemetria falhar nunca derruba a chamada;
- levanta `LLMError` com `safe_message` em PT-BR, para cada camada traduzir
  na exceção que já conhece (`ExternalServiceError`, `EmbeddingUnavailable`).

O client HTTP compartilhado (`get_http_client`) continua em
`excavator_service` e é importado de forma preguiçosa: importar no topo
criaria ciclo (excavator_service importa este módulo).
"""
import time
from dataclasses import dataclass
from decimal import Decimal

import httpx
import structlog

from app.config import settings
from app.exceptions import BudgetExceededError
from app.logging_config import get_logger, redact_text
from app.services.llm_pricing import cost_usd, default_price, extract_usage

logger = get_logger(__name__)

OPENROUTER_BASE = "https://openrouter.ai/api/v1"

# Mensagens SEGURAS (vão para o usuário). O detalhe técnico — status, corpo
# cru do provedor — fica no log, com o request_id.
_SAFE = {
    "timeout": "O serviço de IA demorou para responder. Tente novamente.",
    "network": "Não foi possível conectar ao serviço de IA. Tente novamente.",
    "http": "Não foi possível gerar a resposta agora. Tente novamente.",
    "payload": "A IA retornou uma resposta que não conseguimos ler. Tente novamente.",
}


class LLMError(RuntimeError):
    """Falha de chamada de IA, com mensagem segura separada do detalhe.

    `str(exc)` é o detalhe técnico (log); `safe_message` é o texto que pode
    chegar ao cliente.
    """

    def __init__(
        self,
        kind: str,
        safe_message: str,
        detail: str = "",
        status: int | None = None,
    ):
        super().__init__(detail or safe_message)
        self.kind = kind
        self.safe_message = safe_message
        self.detail = detail
        self.status = status


@dataclass(slots=True)
class LLMResult:
    """Resultado de uma chamada: conteúdo, medição e id da linha gravada."""

    content: str = ""
    vectors: list[list[float]] | None = None
    tokens_in: int = 0
    tokens_out: int = 0
    latency_ms: int = 0
    cost_usd: float = 0.0
    model: str = ""
    status: str = "ok"
    call_id: int | None = None


def request_id() -> str | None:
    """`request_id` da request atual (contextvars) — None fora de request."""
    try:
        return structlog.contextvars.get_contextvars().get("request_id")
    except Exception:  # pragma: no cover — contextvars sempre disponível
        return None


def _preview(text: str | None) -> str | None:
    """Trecho do texto para depuração — NULL por padrão.

    Guardar prompt inteiro é dobrar a PII no banco (LGPD). Quando ligado,
    o trecho é truncado e passa pelo MESMO redactor do log.
    """
    if not text or not settings.llmops_store_prompts:
        return None
    return redact_text(text[: settings.llmops_preview_chars])


class LLMClient:
    """Uma instância por request (ou por job) com o seu `AiCallRepository`."""

    def __init__(self, recorder=None, http_getter=None):
        self.recorder = recorder
        self._http_getter = http_getter

    # ── infraestrutura ──────────────────────────────────────────────
    def _http(self) -> httpx.AsyncClient:
        if self._http_getter is not None:
            return self._http_getter()
        # Import preguiçoso: evita ciclo com excavator_service.
        from app.services.excavator_service import get_http_client

        return get_http_client()

    def _budget_guard(self, **base) -> None:
        """Barra a chamada quando o teto diário do usuário já foi atingido.

        O corte acontece ANTES da requisição: um painel que só avisa depois
        de gastar não protege orçamento nenhum. Sem `recorder` (testes, uso
        avulso) ou com o teto desligado, não há o que checar.

        A tentativa barrada também é telemetria: o painel mostra quantas
        chamadas o teto impediu.
        """
        if settings.llmops_daily_budget_usd <= 0:
            return
        user_id = getattr(self.recorder, "user_id", None)
        db = getattr(self.recorder, "db", None)
        if user_id is None or db is None:
            return
        # Import preguiçoso: o budget consulta repositories e não deve
        # entrar no grafo de importação do cliente de IA.
        from app.repositories.cost_repository import CostRepository
        from app.services.budget_service import BudgetService

        try:
            BudgetService(CostRepository(db, user_id)).check()
        except BudgetExceededError:
            self._record(
                **base, status="error", error_code="budget_exceeded", latency_ms=0
            )
            # Também é evento de segurança: o teto é uma defesa, e a aba
            # de Guardrails mostra quantas chamadas ela barrou.
            from app.services.security_service import record_event

            record_event(db, "budget_exceeded", user_id=user_id)
            raise

    def _price_for(self, model: str):
        if self.recorder is not None:
            return self.recorder.price_for(model)
        return default_price(model)

    def _record(self, **campos) -> int | None:
        """Grava a chamada e devolve o id (None sem recorder ou em falha).

        Telemetria é acessório: qualquer erro aqui vira warning e a
        chamada de IA segue. Um painel de custo nunca pode derrubar o
        produto que ele observa.
        """
        if self.recorder is None:
            return None
        try:
            row = self.recorder.create(request_id=request_id(), **campos)
        except Exception as exc:  # noqa: BLE001
            logger.warning("ai_call_record_failed", error=str(exc))
            return None
        call_id = row.id if row is not None else None
        # Mesmo ponto que grava `ai_calls` emite o span do trace (no-op
        # sem OTLP configurado): tela e waterfall nunca divergem.
        from app.observability import emit_llm_span

        emit_llm_span(
            feature=campos.get("feature", "llm"),
            provider=campos.get("provider", "openrouter"),
            model=campos.get("model", ""),
            status=campos.get("status", "ok"),
            latency_ms=campos.get("latency_ms", 0) or 0,
            tokens_in=campos.get("tokens_in", 0) or 0,
            tokens_out=campos.get("tokens_out", 0) or 0,
            cost_usd=float(campos.get("cost_usd", 0) or 0),
            call_id=call_id,
            lead_id=campos.get("lead_id"),
        )
        return call_id

    @staticmethod
    def _embed_http(timeout: float) -> httpx.AsyncClient:
        """Client próprio do endpoint de embeddings (timeout diferente)."""
        return httpx.AsyncClient(timeout=timeout)

    @staticmethod
    def _cost(model: str, tokens_in: int, tokens_out: int, price) -> Decimal:
        if price is None:
            logger.warning("llm_price_unknown", model=model)
        return Decimal(str(round(cost_usd(tokens_in, tokens_out, price), 8)))

    # ── chat ────────────────────────────────────────────────────────
    async def chat(
        self,
        *,
        feature: str,
        messages: list[dict],
        model: str | None = None,
        temperature: float = 0.4,
        max_tokens: int = 1200,
        timeout: float = 60,
        extra_payload: dict | None = None,
        prompt_version: str | None = None,
        lead_id: int | None = None,
        batch_id: str | None = None,
    ) -> LLMResult:
        """Chamada de chat/completions na OpenRouter, medida e registrada."""
        model = model or settings.ai_chat_model
        base = {
            "feature": feature,
            "provider": "openrouter",
            "model": model,
            "prompt_version": prompt_version,
            "lead_id": lead_id,
            "batch_id": batch_id,
        }

        self._budget_guard(**base)

        if not settings.openrouter_api_key:
            self._record(
                **base, status="error", error_code="missing_api_key", latency_ms=0
            )
            raise LLMError(
                "no_key", "OPENROUTER_API_KEY não configurada no .env"
            )

        payload = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if extra_payload:
            payload.update(extra_payload)

        start = time.perf_counter()
        try:
            res = await self._http().post(
                f"{OPENROUTER_BASE}/chat/completions",
                headers={
                    "Authorization": f"Bearer {settings.openrouter_api_key}",
                    "Content-Type": "application/json",
                },
                json=payload,
                timeout=timeout,
            )
        except httpx.TimeoutException:
            latency = int((time.perf_counter() - start) * 1000)
            self._record(
                **base, status="timeout", error_code="timeout", latency_ms=latency
            )
            logger.warning(
                "llm_timeout", feature=feature, model=model, timeout_s=timeout
            )
            raise LLMError("timeout", _SAFE["timeout"]) from None
        except httpx.HTTPError as exc:
            latency = int((time.perf_counter() - start) * 1000)
            self._record(
                **base,
                status="error",
                error_code="network",
                latency_ms=latency,
            )
            logger.warning(
                "llm_network_failed", feature=feature, model=model, error=str(exc)
            )
            raise LLMError("network", _SAFE["network"], detail=str(exc)) from None

        latency = int((time.perf_counter() - start) * 1000)

        if res.status_code != 200:
            self._record(
                **base,
                status="error",
                http_status=res.status_code,
                error_code=f"http_{res.status_code}",
                latency_ms=latency,
            )
            logger.warning(
                "llm_http_error",
                feature=feature,
                model=model,
                status=res.status_code,
                body=res.text[:300],
            )
            raise LLMError(
                "http",
                _SAFE["http"],
                detail=f"OpenRouter {res.status_code}: {res.text[:300]}",
                status=res.status_code,
            )

        try:
            payload_json = res.json()
            content = payload_json["choices"][0]["message"]["content"] or ""
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            self._record(
                **base,
                status="error",
                http_status=200,
                error_code="bad_payload",
                latency_ms=latency,
            )
            logger.warning(
                "llm_bad_payload", feature=feature, model=model, error=str(exc)
            )
            raise LLMError("payload", _SAFE["payload"], detail=str(exc)) from None

        tokens_in, tokens_out = extract_usage(payload_json)
        price = self._price_for(model)
        cost = self._cost(model, tokens_in, tokens_out, price)
        call_id = self._record(
            **base,
            status="ok",
            http_status=200,
            latency_ms=latency,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            cost_usd=cost,
            prompt_preview=_preview(
                "".join(str(m.get("content", "")) for m in messages)
            ),
            response_preview=_preview(content),
        )
        logger.info(
            "llm_call",
            feature=feature,
            model=model,
            latency_ms=latency,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            cost_usd=float(cost),
        )
        return LLMResult(
            content=content,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            latency_ms=latency,
            cost_usd=float(cost),
            model=model,
            status="ok",
            call_id=call_id,
        )

    # ── embeddings ──────────────────────────────────────────────────
    async def embed(
        self,
        *,
        texts: list[str],
        api_key: str,
        base_url: str,
        model: str,
        timeout: float,
        dimensions: int | None = None,
        body: dict | None = None,
        feature: str = "embedding",
        lead_id: int | None = None,
        batch_id: str | None = None,
    ) -> LLMResult:
        """Chamada de embeddings (API compatível com OpenAI), medida.

        Usa um client próprio por chamada, como antes: o endpoint de
        embeddings tem timeout e base URL diferentes do chat.

        `body` permite o chamador mandar o corpo já montado (o
        `EmbeddingService._payload` é a fonte da dimensão pedida).
        """
        base = {
            "feature": feature,
            "provider": "embeddings",
            "model": model,
            "lead_id": lead_id,
            "batch_id": batch_id,
        }
        payload: dict = body or {"model": model, "input": texts}
        if body is None and dimensions:
            payload["dimensions"] = dimensions

        self._budget_guard(**base)

        start = time.perf_counter()
        try:
            async with self._embed_http(timeout) as cliente:
                res = await cliente.post(
                    f"{base_url.rstrip('/')}/embeddings",
                    headers={
                        "Authorization": f"Bearer {api_key}",
                        "Content-Type": "application/json",
                    },
                    json=payload,
                )
        except httpx.HTTPError as exc:
            latency = int((time.perf_counter() - start) * 1000)
            self._record(
                **base, status="error", error_code="network", latency_ms=latency
            )
            logger.warning("llm_embed_network_failed", model=model, error=str(exc))
            raise LLMError("network", _SAFE["network"], detail=str(exc)) from None

        latency = int((time.perf_counter() - start) * 1000)

        if res.status_code != 200:
            self._record(
                **base,
                status="error",
                http_status=res.status_code,
                error_code=f"http_{res.status_code}",
                latency_ms=latency,
            )
            logger.warning(
                "llm_embed_http_error", model=model, status=res.status_code
            )
            raise LLMError(
                "http",
                _SAFE["http"],
                detail=f"provedor respondeu {res.status_code}",
                status=res.status_code,
            )

        try:
            corpo = res.json()
            dados = corpo.get("data") or []
            dados = sorted(dados, key=lambda item: item.get("index", 0))
            vetores = [item["embedding"] for item in dados]
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            self._record(
                **base, status="error", error_code="bad_payload", latency_ms=latency
            )
            raise LLMError("payload", _SAFE["payload"], detail=str(exc)) from None

        # Embeddings reportam um único total; entra como entrada (é o
        # único lado que existe, e é o que o preço cobra).
        #
        # Sem `usage` no corpo, grava 0 — NUNCA estimar por contagem de
        # palavras: um painel de custo que inventa número é pior do que um
        # painel que mostra 0 com o aviso no log. A lacuna é visível (custo
        # 0 em modelo pago) e o warning diz por quê.
        tokens_in, _ = extract_usage(corpo)
        if not tokens_in:
            logger.warning(
                "llm_embed_usage_missing", model=model, textos=len(texts)
            )
        price = self._price_for(model)
        cost = self._cost(model, tokens_in, 0, price)
        call_id = self._record(
            **base,
            status="ok",
            http_status=200,
            latency_ms=latency,
            tokens_in=tokens_in,
            tokens_out=0,
            cost_usd=cost,
            response_preview=None,
        )
        logger.info(
            "llm_embed",
            model=model,
            textos=len(texts),
            tokens_in=tokens_in,
            latency_ms=latency,
        )
        return LLMResult(
            vectors=vetores,
            tokens_in=tokens_in,
            latency_ms=latency,
            cost_usd=float(cost),
            model=model,
            call_id=call_id,
        )
