"use client";

import {
  type CostLine,
  type LlmopsAlert,
  type LlmopsCall,
  type LlmopsCallsPage,
  type LlmopsCosts,
  type LlmopsGuardrails,
  type LlmopsOverview,
  type LlmopsQuality,
  type Periodo,
  type TimeseriesPoint,
  llmopsApi,
} from "@/api/llmops";
import { useCallback, useEffect, useState } from "react";
import styles from "./page.module.css";

type Aba = "visao" | "custos" | "qualidade" | "guardrails" | "requisicoes";

const PERIODOS: { key: Periodo; label: string }[] = [
  { key: "24h", label: "24h" },
  { key: "7d", label: "7 dias" },
  { key: "30d", label: "30 dias" },
];

const FEATURES = [
  { key: "", label: "Todas as features" },
  { key: "copiloto", label: "Copiloto" },
  { key: "classificacao", label: "Classificação" },
  { key: "embedding", label: "Embedding" },
  { key: "excavate", label: "Escavador" },
];

const STATUSES = [
  { key: "", label: "Todos os status" },
  { key: "ok", label: "ok" },
  { key: "error", label: "error" },
  { key: "timeout", label: "timeout" },
  { key: "format_retry", label: "format_retry" },
  { key: "prose_fallback", label: "prose_fallback" },
  { key: "guardrail_blocked", label: "guardrail_blocked" },
];

/** Nome humano do provedor de custo (o valor do banco é técnico). */
const PROVIDER_LABEL: Record<string, string> = {
  openrouter: "OpenRouter (chat e classificação)",
  embeddings: "API de embeddings",
  apify: "Apify (scraping Instagram)",
  tavily: "Tavily (busca web)",
};

/** O que `unidades` significa em cada provedor. */
function unidadeLabel(linha: CostLine): string {
  if (linha.provider === "apify") return "resultados";
  if (linha.provider === "tavily") return "créditos";
  return "tokens";
}

/** Nome humano do evento de segurança (o valor do banco é técnico). */
const EVENTO_LABEL: Record<string, string> = {
  login_failed: "Falhas de login",
  invalid_token: "Token inválido/expirado",
  rate_limited: "Rate limit barrado",
  quota_exceeded: "Cota diária de perfis",
  budget_exceeded: "Teto de gasto atingido",
};

/** Nome humano da violação de guardrail. */
const GUARDRAIL_LABEL: Record<string, string> = {
  price_violation: "Preço divergente do configurado",
  schema_invalid: "Schema inválido na resposta",
  pii_leak: "PII detectada na resposta",
};

/** Nome humano da feature (o valor do banco é técnico). */
const FEATURE_LABEL: Record<string, string> = {
  copiloto: "Copiloto",
  classificacao: "Classificação",
  embedding: "Embedding",
  excavate: "Escavador",
};

// ── Formatadores (pt-BR) ─────────────────────────────────────────
function usd(valor: number): string {
  // Custo de 1 chamada de embedding é fracionário: 6 casas evitam "US$ 0,00".
  const casas = valor > 0 && valor < 0.01 ? 6 : 2;
  return `US$ ${valor.toLocaleString("pt-BR", {
    minimumFractionDigits: casas,
    maximumFractionDigits: casas,
  })}`;
}

function numero(valor: number): string {
  return valor.toLocaleString("pt-BR");
}

function percentual(valor: number): string {
  return `${(valor * 100).toFixed(1)}%`;
}

function latencia(ms: number): string {
  if (ms >= 1000) return `${(ms / 1000).toLocaleString("pt-BR", { maximumFractionDigits: 1 })} s`;
  return `${ms} ms`;
}

/** `created_at` vem sem fuso (UTC, coluna sem timezone) → anexa Z.
 *  Datas com offset (`renova_em` em BRT) já trazem o fuso e são usadas como estão. */
function quando(iso: string): string {
  const comFuso = /Z$|[+-]\d{2}:\d{2}$/.test(iso) ? iso : `${iso}Z`;
  const data = new Date(comFuso);
  if (Number.isNaN(data.getTime())) return iso;
  return data.toLocaleString("pt-BR", {
    day: "2-digit",
    month: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
}

/** "2026-11-30T14:00" → "14:00"; "2026-11-30" → "30/11". */
function rotuloBucket(bucket: string): string {
  if (bucket.includes("T")) return bucket.slice(11, 16);
  return `${bucket.slice(8, 10)}/${bucket.slice(5, 7)}`;
}

function statusClasse(status: string): string {
  if (status === "ok") return styles.statusOk;
  if (status === "guardrail_blocked") return styles.statusGuard;
  if (status === "format_retry" || status === "prose_fallback") return styles.statusWarn;
  return styles.statusError;
}

// ── Componentes locais ───────────────────────────────────────────
interface StatProps {
  label: string;
  value: string;
  hint?: string;
  alerta?: boolean;
}

function Stat({ label, value, hint, alerta }: StatProps) {
  return (
    <div className={`${styles.stat} ${alerta ? styles.statAlert : ""}`}>
      <span className={styles.statLabel}>{label}</span>
      <span className={styles.statValue}>{value}</span>
      {hint ? <span className={styles.statHint}>{hint}</span> : null}
    </div>
  );
}

interface BarChartProps {
  pontos: TimeseriesPoint[];
  valor: (ponto: TimeseriesPoint) => number;
  formatar: (valor: number) => string;
  titulo: string;
}

/**
 * Gráfico de barras em CSS puro.
 *
 * Sem lib de gráfico no projeto: 25–31 barras é uma linha de flexbox, e
 * uma dependência a mais no bundle (recharts ~500 kB) não se paga.
 */
function BarChart({ pontos, valor, formatar, titulo }: BarChartProps) {
  const maximo = pontos.reduce((maior, ponto) => Math.max(maior, valor(ponto)), 0);

  return (
    <section className={styles.chart}>
      <div className={styles.chartHeader}>
        <h3 className={styles.chartTitle}>{titulo}</h3>
        <span className={styles.chartMax}>máx. {formatar(maximo)}</span>
      </div>
      <div className={styles.bars} role="img" aria-label={`${titulo} — máximo ${formatar(maximo)}`}>
        {pontos.map((ponto) => {
          const atual = valor(ponto);
          const altura = maximo > 0 ? Math.max((atual / maximo) * 100, atual > 0 ? 3 : 0) : 0;
          return (
            <div
              key={ponto.bucket}
              className={styles.barCol}
              title={`${rotuloBucket(ponto.bucket)} — ${formatar(atual)}`}
            >
              <div
                className={`${styles.bar} ${atual === 0 ? styles.barZero : ""}`}
                style={{ height: `${altura}%` }}
              />
            </div>
          );
        })}
      </div>
      {pontos.length > 0 ? (
        <div className={styles.chartAxis}>
          <span>{rotuloBucket(pontos[0].bucket)}</span>
          <span>{rotuloBucket(pontos[pontos.length - 1].bucket)}</span>
        </div>
      ) : null}
    </section>
  );
}

// ── Página ───────────────────────────────────────────────────────
export default function LlmopsPage() {
  const [aba, setAba] = useState<Aba>("visao");
  const [periodo, setPeriodo] = useState<Periodo>("24h");

  const [resumo, setResumo] = useState<LlmopsOverview | null>(null);
  const [serie, setSerie] = useState<TimeseriesPoint[]>([]);
  const [errosRecentes, setErrosRecentes] = useState<LlmopsCall[]>([]);
  const [carregandoResumo, setCarregandoResumo] = useState(true);

  const [chamadas, setChamadas] = useState<LlmopsCallsPage | null>(null);
  const [filtroFeature, setFiltroFeature] = useState("");
  const [filtroStatus, setFiltroStatus] = useState("");
  const [pagina, setPagina] = useState(1);
  const [carregandoChamadas, setCarregandoChamadas] = useState(false);

  const [custos, setCustos] = useState<LlmopsCosts | null>(null);
  const [carregandoCustos, setCarregandoCustos] = useState(false);

  const [qualidade, setQualidade] = useState<LlmopsQuality | null>(null);
  const [carregandoQualidade, setCarregandoQualidade] = useState(false);

  const [guardrails, setGuardrails] = useState<LlmopsGuardrails | null>(null);
  const [carregandoGuardrails, setCarregandoGuardrails] = useState(false);

  const [alertas, setAlertas] = useState<LlmopsAlert[]>([]);

  const [detalhe, setDetalhe] = useState<LlmopsCall | null>(null);
  const [copiado, setCopiado] = useState(false);
  const [erro, setErro] = useState<string | null>(null);

  // Série por hora em 24h; por dia em janelas maiores (granularidade útil).
  const bucket = periodo === "24h" ? "hour" : "day";

  const carregarResumo = useCallback(async () => {
    setCarregandoResumo(true);
    try {
      const [overview, pontos, falhas, avisos] = await Promise.all([
        llmopsApi.overview(periodo),
        llmopsApi.timeseries(periodo, bucket),
        llmopsApi.calls({ range: periodo, status: "error", page_size: 5 }),
        llmopsApi.alerts(periodo),
      ]);
      setResumo(overview);
      setSerie(pontos);
      setErrosRecentes(falhas.itens);
      setAlertas(avisos.alertas);
      setErro(null);
    } catch (err) {
      setErro(err instanceof Error ? err.message : "Erro ao carregar as métricas");
    } finally {
      setCarregandoResumo(false);
    }
  }, [periodo, bucket]);

  const carregarChamadas = useCallback(async () => {
    setCarregandoChamadas(true);
    try {
      const dados = await llmopsApi.calls({
        range: periodo,
        feature: filtroFeature,
        status: filtroStatus,
        page: pagina,
        page_size: 25,
      });
      setChamadas(dados);
      setErro(null);
    } catch (err) {
      setErro(err instanceof Error ? err.message : "Erro ao carregar as requisições");
    } finally {
      setCarregandoChamadas(false);
    }
  }, [periodo, filtroFeature, filtroStatus, pagina]);

  const carregarCustos = useCallback(async () => {
    setCarregandoCustos(true);
    try {
      setCustos(await llmopsApi.costs(periodo));
      setErro(null);
    } catch (err) {
      setErro(err instanceof Error ? err.message : "Erro ao carregar os custos");
    } finally {
      setCarregandoCustos(false);
    }
  }, [periodo]);

  const carregarQualidade = useCallback(async () => {
    setCarregandoQualidade(true);
    try {
      setQualidade(await llmopsApi.quality(periodo));
      setErro(null);
    } catch (err) {
      setErro(err instanceof Error ? err.message : "Erro ao carregar a qualidade");
    } finally {
      setCarregandoQualidade(false);
    }
  }, [periodo]);

  const carregarGuardrails = useCallback(async () => {
    setCarregandoGuardrails(true);
    try {
      setGuardrails(await llmopsApi.guardrails(periodo));
      setErro(null);
    } catch (err) {
      setErro(err instanceof Error ? err.message : "Erro ao carregar os guardrails");
    } finally {
      setCarregandoGuardrails(false);
    }
  }, [periodo]);

  useEffect(() => {
    carregarResumo();
  }, [carregarResumo]);

  useEffect(() => {
    if (aba === "requisicoes") carregarChamadas();
    if (aba === "custos") carregarCustos();
    if (aba === "qualidade") carregarQualidade();
    if (aba === "guardrails") carregarGuardrails();
  }, [aba, carregarChamadas, carregarCustos, carregarQualidade, carregarGuardrails]);

  // Esc fecha o detalhe: o painel não prende o usuário (não é modal).
  useEffect(() => {
    if (!detalhe) return;
    const aoTeclar = (event: KeyboardEvent) => {
      if (event.key === "Escape") setDetalhe(null);
    };
    window.addEventListener("keydown", aoTeclar);
    return () => window.removeEventListener("keydown", aoTeclar);
  }, [detalhe]);

  function trocarPeriodo(novo: Periodo) {
    setPeriodo(novo);
    setPagina(1);
  }

  async function copiarRequestId() {
    if (!detalhe?.request_id) return;
    try {
      await navigator.clipboard.writeText(detalhe.request_id);
      setCopiado(true);
      setTimeout(() => setCopiado(false), 1500);
    } catch {
      // Navegador sem permissão de clipboard: o id continua visível na tela.
      setCopiado(false);
    }
  }

  const totalPaginas = chamadas ? Math.max(1, Math.ceil(chamadas.total / chamadas.page_size)) : 1;
  const inicio =
    chamadas && chamadas.itens.length > 0 ? (chamadas.page - 1) * chamadas.page_size + 1 : 0;
  const fim = chamadas ? inicio + chamadas.itens.length - 1 : 0;

  return (
    <div className={styles.container}>
      <header className={styles.header}>
        <div>
          <h1 className={styles.title}>LLMOps</h1>
          <p className={styles.subtitle}>
            Custo, latência, erro e guardrails de cada chamada de IA — por usuário.
          </p>
        </div>
        <fieldset className={styles.periodos}>
          <legend className={styles.srOnly}>Período das métricas</legend>
          {PERIODOS.map((item) => (
            <button
              key={item.key}
              type="button"
              className={`${styles.periodoBtn} ${periodo === item.key ? styles.periodoAtivo : ""}`}
              onClick={() => trocarPeriodo(item.key)}
              aria-pressed={periodo === item.key}
            >
              {item.label}
            </button>
          ))}
        </fieldset>
      </header>

      {erro ? (
        <div className={styles.errorBanner} role="alert">
          <span>{erro}</span>
          <button type="button" onClick={() => setErro(null)} aria-label="Fechar aviso">
            ✕
          </button>
        </div>
      ) : null}

      <div className={styles.tabs} role="tablist" aria-label="Seções do painel">
        <button
          type="button"
          role="tab"
          aria-selected={aba === "visao"}
          className={`${styles.tab} ${aba === "visao" ? styles.tabAtiva : ""}`}
          onClick={() => setAba("visao")}
        >
          Visão geral
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={aba === "custos"}
          className={`${styles.tab} ${aba === "custos" ? styles.tabAtiva : ""}`}
          onClick={() => setAba("custos")}
        >
          Custos
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={aba === "qualidade"}
          className={`${styles.tab} ${aba === "qualidade" ? styles.tabAtiva : ""}`}
          onClick={() => setAba("qualidade")}
        >
          Qualidade
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={aba === "guardrails"}
          className={`${styles.tab} ${aba === "guardrails" ? styles.tabAtiva : ""}`}
          onClick={() => setAba("guardrails")}
        >
          Guardrails
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={aba === "requisicoes"}
          className={`${styles.tab} ${aba === "requisicoes" ? styles.tabAtiva : ""}`}
          onClick={() => setAba("requisicoes")}
        >
          Requisições
        </button>
      </div>

      {/* ── Visão geral ─────────────────────────────────────────── */}
      {aba === "visao" ? (
        <div className={styles.body}>
          {carregandoResumo && !resumo ? (
            <p className={styles.loading}>Carregando métricas…</p>
          ) : resumo ? (
            <>
              {alertas.length > 0 ? (
                <ul className={styles.alertList} aria-label="Alertas do período">
                  {alertas.map((alerta) => (
                    <li
                      key={alerta.kind}
                      className={`${styles.alertItem} ${
                        alerta.severity === "critico"
                          ? styles.alertCritico
                          : alerta.severity === "aviso"
                            ? styles.alertAviso
                            : styles.alertInfo
                      }`}
                    >
                      <span className={styles.alertTitle}>{alerta.titulo}</span>
                      <span className={styles.alertDetail}>{alerta.detalhe}</span>
                    </li>
                  ))}
                </ul>
              ) : null}

              <div className={styles.stats}>
                <Stat
                  label="Chamadas"
                  value={numero(resumo.chamadas)}
                  hint={`no período de ${periodo}`}
                />
                <Stat
                  label="Custo"
                  value={usd(resumo.custo_usd)}
                  hint={
                    resumo.custo_usd === 0 && resumo.chamadas > 0
                      ? "modelo :free — custo real é zero"
                      : `${numero(resumo.tokens_in + resumo.tokens_out)} tokens`
                  }
                />
                <Stat
                  label="Latência p95"
                  value={latencia(resumo.latencia_p95)}
                  hint={`p50 ${latencia(resumo.latencia_p50)}`}
                />
                <Stat
                  label="Taxa de erro"
                  value={percentual(resumo.taxa_erro)}
                  hint={`${resumo.erros} de ${resumo.chamadas}`}
                  alerta={resumo.taxa_erro >= 0.1}
                />
                <Stat
                  label="Bloqueios de guardrail"
                  value={numero(resumo.bloqueios_guardrail)}
                  hint="preço divergente barrado"
                  alerta={resumo.bloqueios_guardrail > 0}
                />
                <Stat
                  label="Retries de formato"
                  value={numero(resumo.retries_formato)}
                  hint="1ª resposta fora do JSON"
                />
              </div>

              <div className={styles.charts}>
                <BarChart
                  pontos={serie}
                  valor={(ponto) => ponto.chamadas}
                  formatar={(valor) => numero(valor)}
                  titulo="Chamadas por período"
                />
                <BarChart
                  pontos={serie}
                  valor={(ponto) => ponto.custo_usd}
                  formatar={usd}
                  titulo="Custo por período"
                />
              </div>

              <div className={styles.grid}>
                <section className={styles.card}>
                  <h3 className={styles.cardTitle}>Por feature</h3>
                  {resumo.por_feature.length === 0 ? (
                    <p className={styles.cardEmpty}>Nenhuma chamada no período.</p>
                  ) : (
                    <table className={styles.miniTable}>
                      <thead>
                        <tr>
                          <th>Feature</th>
                          <th>Chamadas</th>
                          <th>Custo</th>
                          <th>p95</th>
                        </tr>
                      </thead>
                      <tbody>
                        {resumo.por_feature.map((item) => (
                          <tr key={item.feature}>
                            <td>{FEATURE_LABEL[item.feature] ?? item.feature}</td>
                            <td>
                              {numero(item.chamadas)}
                              {item.erros > 0 ? (
                                <span className={styles.errosTag}> · {item.erros} err</span>
                              ) : null}
                            </td>
                            <td>{usd(item.custo_usd)}</td>
                            <td>{latencia(item.latencia_p95)}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  )}
                </section>

                <section className={styles.card}>
                  <h3 className={styles.cardTitle}>Por modelo</h3>
                  {resumo.por_modelo.length === 0 ? (
                    <p className={styles.cardEmpty}>Nenhuma chamada no período.</p>
                  ) : (
                    <table className={styles.miniTable}>
                      <thead>
                        <tr>
                          <th>Modelo</th>
                          <th>Chamadas</th>
                          <th>Tokens</th>
                          <th>Custo</th>
                        </tr>
                      </thead>
                      <tbody>
                        {resumo.por_modelo.map((item) => (
                          <tr key={item.model}>
                            <td className={styles.modelCell}>{item.model}</td>
                            <td>{numero(item.chamadas)}</td>
                            <td>{numero(item.tokens_in + item.tokens_out)}</td>
                            <td>{usd(item.custo_usd)}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  )}
                </section>
              </div>

              <section className={styles.card}>
                <h3 className={styles.cardTitle}>Últimos erros</h3>
                {errosRecentes.length === 0 ? (
                  <p className={styles.cardEmpty}>Nenhum erro registrado no período.</p>
                ) : (
                  <ul className={styles.errorList}>
                    {errosRecentes.map((item) => (
                      <li key={item.id} className={styles.errorItem}>
                        <span className={styles.errorWhen}>{quando(item.created_at)}</span>
                        <span className={styles.errorFeature}>
                          {FEATURE_LABEL[item.feature] ?? item.feature}
                        </span>
                        <span className={styles.errorCode}>
                          {item.error_code ?? item.status}
                          {item.http_status ? ` (HTTP ${item.http_status})` : ""}
                        </span>
                        <button
                          type="button"
                          className={styles.linkBtn}
                          onClick={() => setDetalhe(item)}
                        >
                          detalhes
                        </button>
                      </li>
                    ))}
                  </ul>
                )}
              </section>
            </>
          ) : null}
        </div>
      ) : aba === "requisicoes" ? (
        /* ── Requisições ───────────────────────────────────────── */
        <div className={styles.body}>
          <div className={styles.filters}>
            <select
              className={styles.filterSelect}
              value={filtroFeature}
              aria-label="Filtrar por feature"
              onChange={(event) => {
                setFiltroFeature(event.target.value);
                setPagina(1);
              }}
            >
              {FEATURES.map((item) => (
                <option key={item.key} value={item.key}>
                  {item.label}
                </option>
              ))}
            </select>
            <select
              className={styles.filterSelect}
              value={filtroStatus}
              aria-label="Filtrar por status"
              onChange={(event) => {
                setFiltroStatus(event.target.value);
                setPagina(1);
              }}
            >
              {STATUSES.map((item) => (
                <option key={item.key} value={item.key}>
                  {item.label}
                </option>
              ))}
            </select>
            <button type="button" className={styles.refreshBtn} onClick={carregarChamadas}>
              Atualizar
            </button>
          </div>

          <div className={styles.tableWrapper}>
            <table className={styles.table}>
              <thead>
                <tr>
                  <th>Quando</th>
                  <th>Feature</th>
                  <th>Modelo</th>
                  <th>Status</th>
                  <th>Latência</th>
                  <th>Tokens</th>
                  <th>Custo</th>
                  <th aria-label="Detalhes" />
                </tr>
              </thead>
              <tbody>
                {carregandoChamadas && !chamadas ? (
                  <tr>
                    <td colSpan={8} className={styles.empty}>
                      Carregando…
                    </td>
                  </tr>
                ) : chamadas && chamadas.itens.length > 0 ? (
                  chamadas.itens.map((item) => (
                    <tr key={item.id} className={styles.row}>
                      <td className={styles.cellData}>{quando(item.created_at)}</td>
                      <td>{FEATURE_LABEL[item.feature] ?? item.feature}</td>
                      <td className={styles.modelCell}>{item.model}</td>
                      <td>
                        <span className={`${styles.status} ${statusClasse(item.status)}`}>
                          {item.status}
                        </span>
                        {item.guardrail ? (
                          <span className={styles.guardTag}>{item.guardrail}</span>
                        ) : null}
                      </td>
                      <td className={styles.cellData}>{latencia(item.latency_ms)}</td>
                      <td className={styles.cellData}>
                        {numero(item.tokens_in)} / {numero(item.tokens_out)}
                      </td>
                      <td className={styles.cellData}>{usd(item.custo_usd)}</td>
                      <td className={styles.actionsCell}>
                        <button
                          type="button"
                          className={styles.linkBtn}
                          onClick={() => setDetalhe(item)}
                        >
                          ver
                        </button>
                      </td>
                    </tr>
                  ))
                ) : (
                  <tr>
                    <td colSpan={8} className={styles.empty}>
                      Nenhuma chamada no período. Use o copiloto, o escavador ou a busca do RAG para
                      gerar telemetria.
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>

          {chamadas && chamadas.total > 0 ? (
            <div className={styles.pagination}>
              <span className={styles.paginationInfo}>
                {inicio}–{fim} de {numero(chamadas.total)}
              </span>
              <div className={styles.paginationActions}>
                <button
                  type="button"
                  className={styles.pageBtn}
                  onClick={() => setPagina((atual) => Math.max(1, atual - 1))}
                  disabled={pagina <= 1 || carregandoChamadas}
                >
                  Anterior
                </button>
                <span className={styles.paginationInfo}>
                  {pagina} / {totalPaginas}
                </span>
                <button
                  type="button"
                  className={styles.pageBtn}
                  onClick={() => setPagina((atual) => Math.min(totalPaginas, atual + 1))}
                  disabled={pagina >= totalPaginas || carregandoChamadas}
                >
                  Próxima
                </button>
              </div>
            </div>
          ) : null}
        </div>
      ) : aba === "qualidade" ? (
        /* ── Qualidade ─────────────────────────────────────────── */
        <div className={styles.body}>
          {carregandoQualidade && !qualidade ? (
            <p className={styles.loading}>Carregando qualidade…</p>
          ) : qualidade ? (
            <>
              <div className={styles.stats}>
                <Stat
                  label="Respostas avaliadas"
                  value={numero(qualidade.avaliados)}
                  hint={`no período de ${periodo}`}
                />
                <Stat
                  label="Taxa de aprovação"
                  value={qualidade.avaliados > 0 ? percentual(qualidade.taxa_aprovacao) : "—"}
                  hint={
                    qualidade.avaliados > 0
                      ? `${qualidade.positivos} de ${qualidade.avaliados}`
                      : "sem avaliações"
                  }
                  alerta={qualidade.avaliados > 0 && qualidade.taxa_aprovacao < 0.8}
                />
                <Stat label="👍 Úteis" value={numero(qualidade.positivos)} />
                <Stat
                  label="👎 Ruins"
                  value={numero(qualidade.negativos)}
                  alerta={qualidade.negativos > 0}
                />
              </div>

              <section className={styles.card}>
                <h3 className={styles.cardTitle}>Aprovação por versão do prompt</h3>
                {qualidade.por_prompt_version.length === 0 ? (
                  <p className={styles.cardEmpty}>
                    Nenhuma resposta avaliada no período. Use 👍/👎 no copiloto para alimentar esta
                    aba.
                  </p>
                ) : (
                  <table className={styles.miniTable}>
                    <thead>
                      <tr>
                        <th>Versão</th>
                        <th>Avaliadas</th>
                        <th>👍</th>
                        <th>👎</th>
                        <th>Aprovação</th>
                      </tr>
                    </thead>
                    <tbody>
                      {qualidade.por_prompt_version.map((linha) => (
                        <tr key={linha.prompt_version ?? "sem-versao"}>
                          <td className={styles.modelCell}>{linha.prompt_version ?? "—"}</td>
                          <td>{numero(linha.avaliados)}</td>
                          <td>{numero(linha.positivos)}</td>
                          <td>{numero(linha.negativos)}</td>
                          <td>{percentual(linha.taxa_aprovacao)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
              </section>

              <section className={styles.card}>
                <h3 className={styles.cardTitle}>Últimos 👎</h3>
                {qualidade.ultimos_negativos.length === 0 ? (
                  <p className={styles.cardEmpty}>Nenhuma resposta marcada como ruim no período.</p>
                ) : (
                  <ul className={styles.errorList}>
                    {qualidade.ultimos_negativos.map((item) => (
                      <li key={item.ai_call_id} className={styles.errorItem}>
                        <span className={styles.errorWhen}>{quando(item.created_at)}</span>
                        <span className={styles.errorFeature}>
                          versão {item.prompt_version ?? "—"}
                        </span>
                        <span className={styles.errorCode}>chamada #{item.ai_call_id}</span>
                        {item.reason ? (
                          <span className={styles.errorFeature}>{item.reason}</span>
                        ) : null}
                      </li>
                    ))}
                  </ul>
                )}
              </section>
            </>
          ) : null}
        </div>
      ) : aba === "guardrails" ? (
        /* ── Guardrails e segurança ─────────────────────────────── */
        <div className={styles.body}>
          {carregandoGuardrails && !guardrails ? (
            <p className={styles.loading}>Carregando guardrails…</p>
          ) : guardrails ? (
            <>
              <div className={styles.stats}>
                <Stat
                  label="Respostas barradas"
                  value={numero(guardrails.bloqueios)}
                  hint="guardrail de preço pós-geração"
                  alerta={guardrails.bloqueios > 0}
                />
                <Stat
                  label="Retries de formato"
                  value={numero(guardrails.retries_formato)}
                  hint="1ª resposta fora do JSON"
                />
                <Stat
                  label="Fallback de prosa"
                  value={numero(guardrails.fallback_prosa)}
                  hint="prosa aceita após o retry"
                />
                <Stat
                  label="Eventos de segurança"
                  value={numero(guardrails.total_eventos)}
                  hint="401/429/cota/teto no período"
                  alerta={guardrails.total_eventos > 0}
                />
              </div>

              <div className={styles.grid}>
                <section className={styles.card}>
                  <h3 className={styles.cardTitle}>Violações da IA (por tipo)</h3>
                  {guardrails.violacoes.length === 0 ? (
                    <p className={styles.cardEmpty}>
                      Nenhuma resposta violou o guardrail no período.
                    </p>
                  ) : (
                    <table className={styles.miniTable}>
                      <thead>
                        <tr>
                          <th>Tipo</th>
                          <th>Eventos</th>
                        </tr>
                      </thead>
                      <tbody>
                        {guardrails.violacoes.map((item) => (
                          <tr key={item.kind}>
                            <td>{GUARDRAIL_LABEL[item.kind] ?? item.kind}</td>
                            <td>{numero(item.eventos)}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  )}
                </section>

                <section className={styles.card}>
                  <h3 className={styles.cardTitle}>Defesas da aplicação</h3>
                  {guardrails.eventos.length === 0 ? (
                    <p className={styles.cardEmpty}>Nenhum evento de segurança no período.</p>
                  ) : (
                    <table className={styles.miniTable}>
                      <thead>
                        <tr>
                          <th>Tipo</th>
                          <th>Eventos</th>
                          <th>Último</th>
                        </tr>
                      </thead>
                      <tbody>
                        {guardrails.eventos.map((item) => (
                          <tr key={item.kind}>
                            <td>{EVENTO_LABEL[item.kind] ?? item.kind}</td>
                            <td>{numero(item.eventos)}</td>
                            <td className={styles.cellData}>
                              {item.ultimo ? quando(item.ultimo) : "—"}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  )}
                </section>
              </div>

              <section className={styles.card}>
                <h3 className={styles.cardTitle}>Últimos eventos</h3>
                {guardrails.ultimos.length === 0 ? (
                  <p className={styles.cardEmpty}>
                    Tudo limpo: nenhum 401/429, cota ou teto barrado no período.
                  </p>
                ) : (
                  <ul className={styles.errorList}>
                    {guardrails.ultimos.map((item, indice) => (
                      <li
                        key={`${item.created_at}-${item.kind}-${indice}`}
                        className={styles.errorItem}
                      >
                        <span className={styles.errorWhen}>{quando(item.created_at)}</span>
                        <span className={styles.errorFeature}>
                          {EVENTO_LABEL[item.kind] ?? item.kind}
                        </span>
                        <span className={styles.errorCode}>
                          {item.detail ?? "—"}
                          {item.route ? ` · ${item.route}` : ""}
                        </span>
                        {item.request_id ? (
                          <span className={styles.errorCode}>{item.request_id}</span>
                        ) : null}
                      </li>
                    ))}
                  </ul>
                )}
              </section>
            </>
          ) : null}
        </div>
      ) : (
        /* ── Custos ────────────────────────────────────────────── */
        <div className={styles.body}>
          {carregandoCustos && !custos ? (
            <p className={styles.loading}>Carregando custos…</p>
          ) : custos ? (
            <>
              <div className={styles.stats}>
                <Stat
                  label="Gasto hoje"
                  value={usd(custos.orcamento.gasto_hoje_usd)}
                  hint={
                    custos.orcamento.ativo
                      ? `de ${usd(custos.orcamento.limite_usd)} de teto`
                      : "sem teto diário configurado"
                  }
                  alerta={custos.orcamento.ativo && custos.orcamento.restante_usd === 0}
                />
                <Stat
                  label="Restante do teto"
                  value={custos.orcamento.ativo ? usd(custos.orcamento.restante_usd) : "—"}
                  hint={
                    custos.orcamento.renova_em
                      ? `renova em ${quando(custos.orcamento.renova_em)}`
                      : "LLMOPS_DAILY_BUDGET_USD desligado"
                  }
                />
                <Stat
                  label="Total no período"
                  value={usd(custos.total_usd)}
                  hint={`últimos ${periodo}`}
                />
                <Stat label="Em LLM" value={usd(custos.llm_usd)} hint="tokens medidos" />
                <Stat
                  label="Em ferramentas"
                  value={usd(custos.ferramentas_usd)}
                  hint="Apify + Tavily"
                />
              </div>

              {custos.orcamento.ativo ? (
                <section className={styles.card}>
                  <h3 className={styles.cardTitle}>Teto diário (calendário BRT)</h3>
                  <div className={styles.budgetRow}>
                    <div
                      className={styles.budgetTrack}
                      role="img"
                      aria-label={`${usd(custos.orcamento.gasto_hoje_usd)} de ${usd(
                        custos.orcamento.limite_usd,
                      )} consumidos hoje`}
                    >
                      <div
                        className={`${styles.budgetFill} ${
                          custos.orcamento.restante_usd === 0 ? styles.budgetFull : ""
                        }`}
                        style={{
                          width: `${Math.min(
                            100,
                            (custos.orcamento.gasto_hoje_usd /
                              Math.max(custos.orcamento.limite_usd, 0.000001)) *
                              100,
                          )}%`,
                        }}
                      />
                    </div>
                    <span className={styles.budgetText}>
                      {usd(custos.orcamento.gasto_hoje_usd)} / {usd(custos.orcamento.limite_usd)}
                    </span>
                  </div>
                  {custos.orcamento.restante_usd === 0 ? (
                    <p className={styles.cardEmpty}>
                      Teto atingido: as chamadas de IA estão bloqueadas com 429 até a virada do dia.
                    </p>
                  ) : null}
                </section>
              ) : (
                <p className={styles.cardEmpty}>
                  Nenhum teto diário configurado. Defina <code>LLMOPS_DAILY_BUDGET_USD</code> no
                  backend para bloquear chamadas (429) ao atingir o limite do dia.
                </p>
              )}

              <section className={styles.card}>
                <h3 className={styles.cardTitle}>De onde vem o gasto</h3>
                {custos.linhas.length === 0 ? (
                  <p className={styles.cardEmpty}>Nenhum gasto no período.</p>
                ) : (
                  <table className={styles.miniTable}>
                    <thead>
                      <tr>
                        <th>Provedor</th>
                        <th>Modelo</th>
                        <th>Eventos</th>
                        <th>Unidades</th>
                        <th>Custo</th>
                      </tr>
                    </thead>
                    <tbody>
                      {custos.linhas.map((linha) => (
                        <tr key={`${linha.provider}-${linha.model ?? "tool"}`}>
                          <td>{PROVIDER_LABEL[linha.provider] ?? linha.provider}</td>
                          <td className={styles.modelCell}>{linha.model ?? "—"}</td>
                          <td>{numero(linha.eventos)}</td>
                          <td className={styles.cellData}>
                            {numero(linha.unidades)}{" "}
                            <span className={styles.unidadeTag}>{unidadeLabel(linha)}</span>
                          </td>
                          <td>{usd(linha.custo_usd)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
              </section>
            </>
          ) : null}
        </div>
      )}

      {/* ── Detalhe da chamada ──────────────────────────────────── */}
      {detalhe ? (
        <div className={styles.overlay}>
          <section className={styles.drawer} aria-label={`Detalhes da chamada ${detalhe.id}`}>
            <div className={styles.drawerHeader}>
              <div>
                <h2 className={styles.drawerTitle}>
                  {FEATURE_LABEL[detalhe.feature] ?? detalhe.feature} · #{detalhe.id}
                </h2>
                <p className={styles.drawerSub}>
                  {quando(detalhe.created_at)} · {detalhe.model}
                </p>
              </div>
              <button
                type="button"
                className={styles.closeBtn}
                onClick={() => setDetalhe(null)}
                aria-label="Fechar detalhes"
              >
                ✕
              </button>
            </div>

            <dl className={styles.detailGrid}>
              <div>
                <dt>Status</dt>
                <dd>
                  <span className={`${styles.status} ${statusClasse(detalhe.status)}`}>
                    {detalhe.status}
                  </span>
                  {detalhe.guardrail ? ` · ${detalhe.guardrail}` : ""}
                </dd>
              </div>
              <div>
                <dt>Latência</dt>
                <dd>{latencia(detalhe.latency_ms)}</dd>
              </div>
              <div>
                <dt>Tokens (in / out)</dt>
                <dd>
                  {numero(detalhe.tokens_in)} / {numero(detalhe.tokens_out)}
                </dd>
              </div>
              <div>
                <dt>Custo</dt>
                <dd>{usd(detalhe.custo_usd)}</dd>
              </div>
              <div>
                <dt>HTTP</dt>
                <dd>{detalhe.http_status ?? "—"}</dd>
              </div>
              <div>
                <dt>Versão do prompt</dt>
                <dd>{detalhe.prompt_version ?? "—"}</dd>
              </div>
              <div>
                <dt>Lead</dt>
                <dd>{detalhe.lead_id ?? "—"}</dd>
              </div>
              <div>
                <dt>Erro</dt>
                <dd>{detalhe.error_code ?? "—"}</dd>
              </div>
            </dl>

            <div className={styles.requestIdRow}>
              <span className={styles.detailLabel}>request_id</span>
              <code className={styles.requestId}>{detalhe.request_id ?? "—"}</code>
              {detalhe.request_id ? (
                <button type="button" className={styles.linkBtn} onClick={copiarRequestId}>
                  {copiado ? "copiado ✓" : "copiar"}
                </button>
              ) : null}
            </div>

            {detalhe.prompt_preview ? (
              <div className={styles.previewBlock}>
                <span className={styles.detailLabel}>Prompt (trecho)</span>
                <pre className={styles.preview}>{detalhe.prompt_preview}</pre>
              </div>
            ) : null}
            {detalhe.response_preview ? (
              <div className={styles.previewBlock}>
                <span className={styles.detailLabel}>Resposta (trecho)</span>
                <pre className={styles.preview}>{detalhe.response_preview}</pre>
              </div>
            ) : null}
            {!detalhe.prompt_preview && !detalhe.response_preview ? (
              <p className={styles.drawerNote}>
                Prompt e resposta não são gravados por padrão (PII). Ligue
                <code> LLMOPS_STORE_PROMPTS=true</code> no backend para depurar.
              </p>
            ) : null}
          </section>
        </div>
      ) : null}
    </div>
  );
}
