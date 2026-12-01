"""Schemas do painel LLMOps — overview, série, chamadas, custos e qualidade."""
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class FeatureBreakdown(BaseModel):
    """Uma linha do breakdown por feature (copiloto, classificação…)."""

    feature: str
    chamadas: int
    erros: int
    custo_usd: float
    latencia_p95: int


class ModelBreakdown(BaseModel):
    """Uma linha do breakdown por modelo (inclui tokens, que é o que se paga)."""

    model: str
    chamadas: int
    tokens_in: int
    tokens_out: int
    custo_usd: float


class LlmopsOverview(BaseModel):
    """Cartões + breakdowns da aba Visão geral."""

    periodo: str
    chamadas: int
    erros: int
    # Fração 0..1 (o frontend formata em %).
    taxa_erro: float
    latencia_p50: int
    latencia_p95: int
    tokens_in: int
    tokens_out: int
    custo_usd: float
    bloqueios_guardrail: int
    retries_formato: int
    por_feature: list[FeatureBreakdown]
    por_modelo: list[ModelBreakdown]


class TimeseriesPoint(BaseModel):
    """Um ponto do gráfico (bucket de hora ou de dia)."""

    bucket: str
    chamadas: int
    erros: int
    custo_usd: float
    latencia_p95: int


class LlmopsCall(BaseModel):
    """Uma chamada de IA na tabela de Requisições."""

    id: int
    created_at: datetime
    feature: str
    provider: str
    model: str
    status: str
    http_status: int | None = None
    latency_ms: int
    tokens_in: int
    tokens_out: int
    custo_usd: float
    guardrail: str | None = None
    error_code: str | None = None
    lead_id: int | None = None
    request_id: str | None = None
    prompt_version: str | None = None
    prompt_preview: str | None = None
    response_preview: str | None = None


class LlmopsCallsPage(BaseModel):
    """Página da tabela de Requisições."""

    total: int
    page: int
    page_size: int
    itens: list[LlmopsCall]


class CostLine(BaseModel):
    """Uma linha da aba de Custos: o que foi cobrado e por quem.

    `model` é None nas ferramentas não-LLM (Apify/Tavily cobram por
    unidade, não por modelo) — nesse caso `unidades` e `provider` contam a
    história.
    """

    provider: str
    model: str | None = None
    # Eventos: chamadas de IA ou consumos da ferramenta.
    eventos: int
    # Unidades cobradas: tokens (LLM), resultados (Apify), créditos (Tavily).
    unidades: int
    custo_usd: float


class BudgetInfo(BaseModel):
    """Estado do teto diário de gasto do usuário (calendário BRT)."""

    ativo: bool
    limite_usd: float
    gasto_hoje_usd: float
    restante_usd: float
    # ISO 8601 da próxima meia-noite BRT.
    renova_em: str | None = None


class LlmopsCosts(BaseModel):
    """Aba de Custos: LLM + ferramentas na mesma moeda, e o teto do dia."""

    periodo: str
    total_usd: float
    llm_usd: float
    ferramentas_usd: float
    linhas: list[CostLine]
    orcamento: BudgetInfo


class FeedbackRequest(BaseModel):
    """Voto do vendedor sobre UMA resposta do copiloto."""

    model_config = ConfigDict(extra="forbid")

    ai_call_id: int = Field(..., ge=1)
    rating: Literal["up", "down"]
    reason: str | None = Field(None, max_length=300)


class FeedbackResponse(BaseModel):
    """Estado do voto depois do upsert (reenviar troca, não duplica)."""

    id: int
    ai_call_id: int
    rating: Literal["up", "down"]
    created_at: datetime


class QualityRow(BaseModel):
    """Aprovação de uma versão do prompt de sistema."""

    prompt_version: str | None = None
    avaliados: int
    positivos: int
    negativos: int
    # Fração 0..1 (o frontend formata em %).
    taxa_aprovacao: float


class FeedbackItem(BaseModel):
    """Uma resposta avaliada (usada na lista de 👎 recentes)."""

    ai_call_id: int
    created_at: datetime
    prompt_version: str | None = None
    rating: str
    reason: str | None = None


class LlmopsQuality(BaseModel):
    """Aba Qualidade: aprovação humana e onde ela piora."""

    periodo: str
    avaliados: int
    positivos: int
    negativos: int
    taxa_aprovacao: float
    por_prompt_version: list[QualityRow]
    ultimos_negativos: list[FeedbackItem]


class GuardrailRow(BaseModel):
    """Violação de guardrail por tipo (`price_violation`, `schema_invalid`…)."""

    kind: str
    eventos: int


class SecurityRow(BaseModel):
    """Evento de segurança por tipo, no período."""

    kind: str
    eventos: int
    ultimo: datetime | None = None


class SecurityItem(BaseModel):
    """Um evento de segurança recente (rota e request_id para investigar)."""

    created_at: datetime
    kind: str
    route: str | None = None
    request_id: str | None = None
    detail: str | None = None


class LlmopsGuardrails(BaseModel):
    """Aba Guardrails e segurança: o que a defesa barrou no período."""

    periodo: str
    # Chamadas com guardrail pós-geração (preço, schema…).
    bloqueios: int
    retries_formato: int
    fallback_prosa: int
    violacoes: list[GuardrailRow]
    eventos: list[SecurityRow]
    total_eventos: int
    ultimos: list[SecurityItem]


class LlmopsAlert(BaseModel):
    """Um alerta derivado das métricas (não é evento gravado: é regra)."""

    kind: str
    severity: Literal["critico", "aviso", "info"]
    titulo: str
    detalhe: str
    valor: float | None = None


class LlmopsAlerts(BaseModel):
    """Alertas do período (vazio = tudo dentro do esperado)."""

    periodo: str
    alertas: list[LlmopsAlert]
