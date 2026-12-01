"""Observabilidade opcional: Sentry e OpenTelemetry (OTLP → Langfuse).

Duas camadas, como no plano do LLMOps:

1. **Sempre ligada (grátis):** `ai_calls` + a tela `/llmops`, que não
   dependem de nada aqui.
2. **Opcional (1 env var):** trace profundo. Sem `SENTRY_DSN` e sem
   `OTEL_EXPORTER_OTLP_ENDPOINT`, este módulo é um no-op — o produto não
   fica mais lento nem mais frágil por causa de observabilidade desligada.

Cada chamada de LLM vira um span `llm.<feature>` com modelo, tokens,
latência, custo e status (atributos `gen_ai.*` do padrão OpenTelemetry
semantic conventions, que o Langfuse entende). É o mesmo conjunto de
dados que a tela mostra — o trace só dá o waterfall.
"""
from typing import Any

from app.config import settings
from app.logging_config import get_logger

logger = get_logger(__name__)

# Tracer do OTel quando o trace está ligado (None = no-op).
_tracer: Any = None


def _setup_sentry() -> None:
    """Liga o Sentry quando há DSN (sem DSN, o SDK fica inerte)."""
    if not settings.sentry_dsn:
        return
    try:
        import sentry_sdk

        sentry_sdk.init(
            dsn=settings.sentry_dsn,
            environment=settings.environment,
            # PII fora: o projeto já redige e-mail/token no log; mandar
            # payload de request para um SaaS seria vazar o que redigimos.
            send_default_pii=False,
            traces_sample_rate=settings.sentry_traces_sample_rate,
        )
        logger.info("sentry_enabled", environment=settings.environment)
    except Exception as exc:  # noqa: BLE001 — observabilidade não derruba o app
        logger.warning("sentry_init_failed", error=str(exc))


def _parse_headers(raw: str) -> dict[str, str]:
    """`"Authorization=Basic xyz, X-Foo=1"` → dict (formato OTLP)."""
    headers: dict[str, str] = {}
    for item in raw.split(","):
        chave, _, valor = item.partition("=")
        if chave.strip() and valor.strip():
            headers[chave.strip()] = valor.strip()
    return headers


def _setup_tracing(app) -> None:
    """Liga o OTLP (Langfuse/Collector) quando há endpoint configurado."""
    global _tracer
    if not settings.otel_exporter_otlp_endpoint:
        return
    try:
        from opentelemetry import trace
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
            OTLPSpanExporter,
        )
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor

        endpoint = settings.otel_exporter_otlp_endpoint.rstrip("/")
        if not endpoint.endswith("/v1/traces"):
            endpoint += "/v1/traces"

        provider = TracerProvider(
            resource=Resource.create({"service.name": settings.otel_service_name})
        )
        provider.add_span_processor(
            BatchSpanProcessor(
                OTLPSpanExporter(
                    endpoint=endpoint,
                    headers=_parse_headers(settings.otel_exporter_otlp_headers),
                )
            )
        )
        trace.set_tracer_provider(provider)
        _tracer = provider.get_tracer("syslink")

        # Instrumenta HTTP/fastapi: o trace da request vira o pai do span
        # da chamada de IA dentro dela (waterfall na ferramenta).
        from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

        FastAPIInstrumentor.instrument_app(app, excluded_urls="health")
        logger.info("otel_tracing_enabled", endpoint=endpoint)
    except Exception as exc:  # noqa: BLE001 — trace é acessório
        _tracer = None
        logger.warning("otel_init_failed", error=str(exc))


def setup_observability(app) -> None:
    """Liga Sentry e/ou tracing, conforme as variáveis de ambiente."""
    _setup_sentry()
    _setup_tracing(app)


def tracing_enabled() -> bool:
    return _tracer is not None


def reset_tracing() -> None:
    """Desliga o tracer do processo (usado entre testes)."""
    global _tracer
    _tracer = None


def emit_llm_span(
    *,
    feature: str,
    provider: str,
    model: str,
    status: str,
    latency_ms: int,
    tokens_in: int,
    tokens_out: int,
    cost_usd: float,
    call_id: int | None = None,
    lead_id: int | None = None,
) -> None:
    """Emite um span de UMA chamada de IA (no-op sem trace ligado).

    Chamado do `LLMClient._record`: o mesmo ponto que grava `ai_calls`,
    então tela e trace nunca contam histórias diferentes.
    """
    if _tracer is None:
        return
    try:
        from opentelemetry.trace import Status, StatusCode

        span = _tracer.start_span(f"llm.{feature}")
        atributos = {
            "gen_ai.system": provider,
            "gen_ai.operation.name": feature,
            "gen_ai.request.model": model,
            "gen_ai.usage.input_tokens": tokens_in,
            "gen_ai.usage.output_tokens": tokens_out,
            "llm.latency_ms": latency_ms,
            "llm.cost_usd": cost_usd,
            "llm.status": status,
            "llm.call_id": call_id,
            "llm.lead_id": lead_id,
        }
        for chave, valor in atributos.items():
            if valor is not None:
                span.set_attribute(chave, valor)
        if status != "ok":
            span.set_status(Status(StatusCode.ERROR, status))
        span.end()
    except Exception as exc:  # noqa: BLE001 — trace não derruba chamada
        logger.warning("otel_span_failed", feature=feature, error=str(exc))
