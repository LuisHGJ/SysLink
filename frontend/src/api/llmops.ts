/**
 * Cliente do painel LLMOps (`/api/v1/llmops/*`).
 *
 * Reusa o `request` de `client.ts` — mesmo Bearer, mesma conversão de
 * problem+json e mesmo redirect em 401. Os tipos abaixo espelham os
 * schemas de `backend/app/schemas/llmops_schema.py`.
 */
import { request } from "./client";

/** Mesmos rótulos aceitos pelo backend (`Literal["24h","7d","30d"]`). */
export type Periodo = "24h" | "7d" | "30d";
export type Bucket = "hour" | "day";

export interface FeatureBreakdown {
  feature: string;
  chamadas: number;
  erros: number;
  custo_usd: number;
  latencia_p95: number;
}

export interface ModelBreakdown {
  model: string;
  chamadas: number;
  tokens_in: number;
  tokens_out: number;
  custo_usd: number;
}

export interface LlmopsOverview {
  periodo: Periodo;
  chamadas: number;
  erros: number;
  /** Fração 0..1 — a tela formata em percentual. */
  taxa_erro: number;
  latencia_p50: number;
  latencia_p95: number;
  tokens_in: number;
  tokens_out: number;
  custo_usd: number;
  bloqueios_guardrail: number;
  retries_formato: number;
  por_feature: FeatureBreakdown[];
  por_modelo: ModelBreakdown[];
}

export interface TimeseriesPoint {
  bucket: string;
  chamadas: number;
  erros: number;
  custo_usd: number;
  latencia_p95: number;
}

export interface LlmopsCall {
  id: number;
  created_at: string;
  feature: string;
  provider: string;
  model: string;
  status: string;
  http_status: number | null;
  latency_ms: number;
  tokens_in: number;
  tokens_out: number;
  custo_usd: number;
  guardrail: string | null;
  error_code: string | null;
  lead_id: number | null;
  request_id: string | null;
  prompt_version: string | null;
  prompt_preview: string | null;
  response_preview: string | null;
}

export interface LlmopsCallsPage {
  total: number;
  page: number;
  page_size: number;
  itens: LlmopsCall[];
}

export interface CallsParams {
  range: Periodo;
  feature?: string;
  status?: string;
  page?: number;
  page_size?: number;
}

export interface CostLine {
  /** openrouter | embeddings | apify | tavily */
  provider: string;
  /** null nas ferramentas (cobram por unidade, não por modelo). */
  model: string | null;
  eventos: number;
  /** tokens (LLM), resultados (Apify) ou créditos (Tavily). */
  unidades: number;
  custo_usd: number;
}

export interface BudgetInfo {
  ativo: boolean;
  limite_usd: number;
  gasto_hoje_usd: number;
  restante_usd: number;
  renova_em: string | null;
}

export interface LlmopsCosts {
  periodo: Periodo;
  total_usd: number;
  llm_usd: number;
  ferramentas_usd: number;
  linhas: CostLine[];
  orcamento: BudgetInfo;
}

export interface QualityRow {
  /** Hash de 12 chars do prompt de sistema (null = chamada sem versão). */
  prompt_version: string | null;
  avaliados: number;
  positivos: number;
  negativos: number;
  taxa_aprovacao: number;
}

export interface FeedbackItem {
  ai_call_id: number;
  created_at: string;
  prompt_version: string | null;
  rating: string;
  reason: string | null;
}

export interface LlmopsQuality {
  periodo: Periodo;
  avaliados: number;
  positivos: number;
  negativos: number;
  taxa_aprovacao: number;
  por_prompt_version: QualityRow[];
  ultimos_negativos: FeedbackItem[];
}

export interface GuardrailRow {
  /** price_violation | schema_invalid | pii_leak | … */
  kind: string;
  eventos: number;
}

export interface SecurityRow {
  /** login_failed | invalid_token | rate_limited | quota_exceeded | budget_exceeded */
  kind: string;
  eventos: number;
  ultimo: string | null;
}

export interface SecurityItem {
  created_at: string;
  kind: string;
  route: string | null;
  request_id: string | null;
  detail: string | null;
}

export interface LlmopsGuardrails {
  periodo: Periodo;
  bloqueios: number;
  retries_formato: number;
  fallback_prosa: number;
  violacoes: GuardrailRow[];
  eventos: SecurityRow[];
  total_eventos: number;
  ultimos: SecurityItem[];
}

export interface LlmopsAlert {
  kind: string;
  severity: "critico" | "aviso" | "info";
  titulo: string;
  detalhe: string;
  valor: number | null;
}

export interface LlmopsAlerts {
  periodo: Periodo;
  alertas: LlmopsAlert[];
}

export const llmopsApi = {
  overview: (range: Periodo) => request<LlmopsOverview>(`/api/v1/llmops/overview?range=${range}`),

  costs: (range: Periodo) => request<LlmopsCosts>(`/api/v1/llmops/costs?range=${range}`),

  quality: (range: Periodo) => request<LlmopsQuality>(`/api/v1/llmops/quality?range=${range}`),

  guardrails: (range: Periodo) =>
    request<LlmopsGuardrails>(`/api/v1/llmops/guardrails?range=${range}`),

  alerts: (range: Periodo) => request<LlmopsAlerts>(`/api/v1/llmops/alerts?range=${range}`),

  timeseries: (range: Periodo, bucket: Bucket) =>
    request<TimeseriesPoint[]>(`/api/v1/llmops/timeseries?range=${range}&bucket=${bucket}`),

  calls: ({ range, feature, status, page = 1, page_size = 25 }: CallsParams) => {
    const params = new URLSearchParams({
      range,
      page: String(page),
      page_size: String(page_size),
    });
    if (feature) params.set("feature", feature);
    if (status) params.set("status", status);
    return request<LlmopsCallsPage>(`/api/v1/llmops/calls?${params.toString()}`);
  },
};
