"""Service do painel LLMOps — agrega as chamadas de IA do usuário.

Camada de regra: transforma linhas de `ai_calls` em números de tela
(percentis, taxa de erro, séries por hora/dia, breakdowns). Nenhum SQL
aqui — quem consulta é o `LlmopsRepository`.

Percentil por interpolação linear sobre a amostra ordenada: com poucas
chamadas (o caso real de um lab) é mais estável do que qualquer
aproximação por histograma.
"""
from collections import defaultdict
from datetime import UTC, datetime, timedelta

from app.exceptions import NotFoundError
from app.repositories.llmops_repository import LlmopsRepository
from app.schemas.llmops_schema import (
    BudgetInfo,
    CostLine,
    FeatureBreakdown,
    FeedbackItem,
    FeedbackRequest,
    FeedbackResponse,
    GuardrailRow,
    LlmopsAlert,
    LlmopsAlerts,
    LlmopsCall,
    LlmopsCallsPage,
    LlmopsCosts,
    LlmopsGuardrails,
    LlmopsOverview,
    LlmopsQuality,
    ModelBreakdown,
    QualityRow,
    SecurityItem,
    SecurityRow,
    TimeseriesPoint,
)

# Períodos aceitos pela API (o frontend usa os mesmos rótulos).
RANGES: dict[str, timedelta] = {
    "24h": timedelta(hours=24),
    "7d": timedelta(days=7),
    "30d": timedelta(days=30),
}

# Status que contam como falha na taxa de erro. `format_retry` e
# `prose_fallback` NÃO são erro: a resposta saiu, só custou uma chamada a
# mais — por isso ficam em contadores próprios.
ERROR_STATUSES = {"error", "timeout"}

# Provedores que cobram por UNIDADE (resultado/crédito), não por token: na
# aba de Custos a linha não tem modelo, tem o tipo de unidade cobrada.
TOOL_PROVIDERS = {"apify", "tavily"}

# ── Limiares dos alertas ────────────────────────────────────────
# Abaixo de ALERT_MIN_CALLS a taxa de erro é ruído (1 erro em 3 chamadas
# não é incidente): alerta só com amostra que significa alguma coisa.
ALERT_MIN_CALLS = 10
ALERT_ERROR_WARN = 0.10
ALERT_ERROR_CRIT = 0.25
ALERT_GUARDRAIL_WARN = 0.20
ALERT_RATE_LIMITED = 20
ALERT_LOGIN_FAILED = 10
ALERT_BUDGET_WARN = 0.80


def utcnow() -> datetime:
    """Agora em UTC, naive — o mesmo formato que o banco grava.

    A coluna `ai_calls.created_at` é `timestamp without time zone`
    preenchida por `now()`; comparar com datetime aware daria offset na
    comparação. `utcnow()` está deprecado, então converte-se aqui.
    """
    return datetime.now(UTC).replace(tzinfo=None)


def _percentile(valores: list[int], p: float) -> int:
    """Percentil com interpolação linear (0 se não houver amostra)."""
    if not valores:
        return 0
    ordenado = sorted(valores)
    posicao = (len(ordenado) - 1) * p
    base = int(posicao)
    resto = posicao - base
    if base + 1 < len(ordenado):
        return round(ordenado[base] + (ordenado[base + 1] - ordenado[base]) * resto)
    return round(ordenado[base])


def _bucket_key(momento: datetime, bucket: str) -> str:
    if bucket == "hour":
        return momento.strftime("%Y-%m-%dT%H:00")
    return momento.strftime("%Y-%m-%d")


def _bucket_keys(since: datetime, now: datetime, bucket: str) -> list[str]:
    """Todos os buckets do período, inclusive os vazios.

    Bucket vazio aparece como zero para o gráfico ter base de tempo
    contínua — senão um período sem uso desenharia uma barra só.
    """
    chaves: list[str] = []
    passo = timedelta(hours=1) if bucket == "hour" else timedelta(days=1)
    cursor = since.replace(minute=0, second=0, microsecond=0) if bucket == "hour" else since.replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    while cursor <= now:
        chaves.append(_bucket_key(cursor, bucket))
        cursor += passo
    # Garante o último bucket atual mesmo se `since` estiver no futuro por
    # fuso/arredondamento.
    atual = _bucket_key(now, bucket)
    if not chaves or chaves[-1] != atual:
        chaves.append(atual)
    return chaves


def _as_call(row) -> LlmopsCall:
    return LlmopsCall(
        id=row.id,
        created_at=row.created_at,
        feature=row.feature,
        provider=row.provider,
        model=row.model,
        status=row.status,
        http_status=row.http_status,
        latency_ms=row.latency_ms,
        tokens_in=row.tokens_in,
        tokens_out=row.tokens_out,
        custo_usd=float(row.cost_usd or 0),
        guardrail=row.guardrail,
        error_code=row.error_code,
        lead_id=row.lead_id,
        request_id=row.request_id,
        prompt_version=row.prompt_version,
        prompt_preview=row.prompt_preview,
        response_preview=row.response_preview,
    )


class LlmopsService:
    def __init__(
        self,
        repo: LlmopsRepository,
        cost_repo=None,
        budget=None,
        feedback_repo=None,
        security_repo=None,
    ):
        self.repo = repo
        # Opcionais para os testes que só olham overview/timeseries.
        self.cost_repo = cost_repo
        self.budget = budget
        self.feedback_repo = feedback_repo
        self.security_repo = security_repo

    @staticmethod
    def since(range_key: str, now: datetime | None = None) -> datetime:
        referencia = now or utcnow()
        return referencia - RANGES[range_key]

    # ── Visão geral ─────────────────────────────────────────────────
    def overview(self, range_key: str) -> LlmopsOverview:
        since = self.since(range_key)
        rows = self.repo.rows_between(since)

        latencias = [row.latency_ms or 0 for row in rows]
        erros = sum(1 for row in rows if row.status in ERROR_STATUSES)
        total_custo = sum(float(row.cost_usd or 0) for row in rows)

        por_feature: dict[str, dict] = defaultdict(
            lambda: {"chamadas": 0, "erros": 0, "custo": 0.0, "lat": []}
        )
        por_modelo: dict[str, dict] = defaultdict(
            lambda: {"chamadas": 0, "tokens_in": 0, "tokens_out": 0, "custo": 0.0}
        )
        for row in rows:
            feature = por_feature[row.feature]
            feature["chamadas"] += 1
            feature["custo"] += float(row.cost_usd or 0)
            feature["lat"].append(row.latency_ms or 0)
            if row.status in ERROR_STATUSES:
                feature["erros"] += 1

            modelo = por_modelo[row.model]
            modelo["chamadas"] += 1
            modelo["tokens_in"] += row.tokens_in or 0
            modelo["tokens_out"] += row.tokens_out or 0
            modelo["custo"] += float(row.cost_usd or 0)

        return LlmopsOverview(
            periodo=range_key,
            chamadas=len(rows),
            erros=erros,
            taxa_erro=(erros / len(rows)) if rows else 0.0,
            latencia_p50=_percentile(latencias, 0.50),
            latencia_p95=_percentile(latencias, 0.95),
            tokens_in=sum(row.tokens_in or 0 for row in rows),
            tokens_out=sum(row.tokens_out or 0 for row in rows),
            custo_usd=round(total_custo, 8),
            bloqueios_guardrail=sum(
                1 for row in rows if row.status == "guardrail_blocked"
            ),
            retries_formato=sum(1 for row in rows if row.status == "format_retry"),
            por_feature=[
                FeatureBreakdown(
                    feature=nome,
                    chamadas=dados["chamadas"],
                    erros=dados["erros"],
                    custo_usd=round(dados["custo"], 8),
                    latencia_p95=_percentile(dados["lat"], 0.95),
                )
                for nome, dados in sorted(
                    por_feature.items(), key=lambda item: item[1]["chamadas"], reverse=True
                )
            ],
            por_modelo=[
                ModelBreakdown(
                    model=nome,
                    chamadas=dados["chamadas"],
                    tokens_in=dados["tokens_in"],
                    tokens_out=dados["tokens_out"],
                    custo_usd=round(dados["custo"], 8),
                )
                for nome, dados in sorted(
                    por_modelo.items(), key=lambda item: item[1]["chamadas"], reverse=True
                )
            ],
        )

    # ── Série temporal ──────────────────────────────────────────────
    def timeseries(self, range_key: str, bucket: str) -> list[TimeseriesPoint]:
        now = utcnow()
        since = self.since(range_key, now)
        rows = self.repo.rows_between(since)

        acumulado: dict[str, dict] = defaultdict(
            lambda: {"chamadas": 0, "erros": 0, "custo": 0.0, "lat": []}
        )
        for row in rows:
            ponto = acumulado[_bucket_key(row.created_at, bucket)]
            ponto["chamadas"] += 1
            ponto["custo"] += float(row.cost_usd or 0)
            ponto["lat"].append(row.latency_ms or 0)
            if row.status in ERROR_STATUSES:
                ponto["erros"] += 1

        return [
            TimeseriesPoint(
                bucket=chave,
                chamadas=acumulado[chave]["chamadas"],
                erros=acumulado[chave]["erros"],
                custo_usd=round(acumulado[chave]["custo"], 8),
                latencia_p95=_percentile(acumulado[chave]["lat"], 0.95),
            )
            for chave in _bucket_keys(since, now, bucket)
        ]

    # ── Custos ──────────────────────────────────────────────────────
    def costs(self, range_key: str) -> LlmopsCosts:
        """Gasto do período em US$: LLM + Apify/Tavily, e o teto do dia.

        LLM é agrupado por (provedor, modelo) e mostra tokens; ferramenta é
        agrupada por (provedor, unidade) e mostra resultados/créditos. As
        duas entram na mesma soma — é a conta que o dono do produto paga.
        """
        since = self.since(range_key)

        # Uma linha por (provedor, chave): o modelo no LLM, a unidade
        # cobrada (`result`/`credit`) na ferramenta.
        acumulado: dict[tuple[str, str | None], dict] = defaultdict(
            lambda: {"eventos": 0, "unidades": 0, "custo": 0.0}
        )

        def somar(provider: str, chave: str | None, unidades: int, custo: float) -> None:
            dados = acumulado[(provider, chave)]
            dados["eventos"] += 1
            dados["unidades"] += unidades
            dados["custo"] += custo

        total_llm = 0.0
        for row in self.repo.rows_between(since):
            custo = float(row.cost_usd or 0)
            total_llm += custo
            somar(
                row.provider,
                row.model,
                (row.tokens_in or 0) + (row.tokens_out or 0),
                custo,
            )

        total_ferramentas = 0.0
        if self.cost_repo is not None:
            for row in self.cost_repo.external_rows(since):
                custo = float(row.cost_usd or 0)
                total_ferramentas += custo
                somar(row.provider, row.unit_kind, row.units or 0, custo)

        orcamento = (
            BudgetInfo(**self.budget.snapshot())
            if self.budget is not None
            else BudgetInfo(
                ativo=False, limite_usd=0.0, gasto_hoje_usd=0.0, restante_usd=0.0
            )
        )

        return LlmopsCosts(
            periodo=range_key,
            total_usd=round(total_llm + total_ferramentas, 8),
            llm_usd=round(total_llm, 8),
            ferramentas_usd=round(total_ferramentas, 8),
            linhas=[
                CostLine(
                    provider=provedor,
                    model=None if provedor in TOOL_PROVIDERS else chave,
                    eventos=dados["eventos"],
                    unidades=dados["unidades"],
                    custo_usd=round(dados["custo"], 8),
                )
                for (provedor, chave), dados in sorted(
                    acumulado.items(),
                    key=lambda item: item[1]["custo"],
                    reverse=True,
                )
            ],
            orcamento=orcamento,
        )

    # ── Qualidade ───────────────────────────────────────────────────
    def feedback(self, payload: FeedbackRequest) -> FeedbackResponse:
        """Registra (ou troca) o voto de uma resposta do copiloto.

        Só chamada do PRÓPRIO usuário pode ser avaliada — id alheio ou
        inexistente responde 404, sem revelar existência.
        """
        call = self.repo.get_call(payload.ai_call_id)
        if call is None:
            raise NotFoundError("Chamada de IA não encontrada")
        row = self.feedback_repo.upsert(
            ai_call_id=call.id,
            rating=payload.rating,
            reason=payload.reason,
            prompt_version=call.prompt_version,
            lead_id=call.lead_id,
        )
        return FeedbackResponse(
            id=row.id,
            ai_call_id=row.ai_call_id,
            rating=row.rating,
            created_at=row.created_at,
        )

    def quality(self, range_key: str) -> LlmopsQuality:
        """Aprovação humana do período, quebrada por versão do prompt.

        Sem `prompt_version` no agrupamento, uma queda de qualidade não
        teria como ser ligada à mudança de prompt que a causou.
        """
        rows = self.feedback_repo.rows_between(self.since(range_key))

        por_versao: dict[str | None, dict] = defaultdict(
            lambda: {"positivos": 0, "negativos": 0}
        )
        positivos = 0
        for row in rows:
            dados = por_versao[row.prompt_version]
            if row.rating == "up":
                positivos += 1
                dados["positivos"] += 1
            else:
                dados["negativos"] += 1

        total = len(rows)
        return LlmopsQuality(
            periodo=range_key,
            avaliados=total,
            positivos=positivos,
            negativos=total - positivos,
            taxa_aprovacao=(positivos / total) if total else 0.0,
            por_prompt_version=[
                QualityRow(
                    prompt_version=versao,
                    avaliados=dados["positivos"] + dados["negativos"],
                    positivos=dados["positivos"],
                    negativos=dados["negativos"],
                    taxa_aprovacao=dados["positivos"]
                    / (dados["positivos"] + dados["negativos"]),
                )
                for versao, dados in sorted(
                    por_versao.items(),
                    key=lambda item: item[1]["positivos"] + item[1]["negativos"],
                    reverse=True,
                )
            ],
            ultimos_negativos=[
                FeedbackItem(
                    ai_call_id=row.ai_call_id,
                    created_at=row.created_at,
                    prompt_version=row.prompt_version,
                    rating=row.rating,
                    reason=row.reason,
                )
                for row in rows
                if row.rating == "down"
            ][:5],
        )

    # ── Guardrails e segurança ──────────────────────────────────────
    def guardrails(self, range_key: str) -> LlmopsGuardrails:
        """O que a defesa barrou: guardrails da IA + eventos de segurança.

        Duas fontes, duas perguntas diferentes: `ai_calls` conta o que a IA
        gerou e foi REJEITADO (preço divergente, retry de formato);
        `security_events` conta o que a APLICAÇÃO barrou (token inválido,
        rate limit, teto de gasto, cota).
        """
        since = self.since(range_key)
        rows = self.repo.rows_between(since)

        violacoes: dict[str, int] = defaultdict(int)
        for row in rows:
            if row.guardrail:
                violacoes[row.guardrail] += 1

        eventos = self.security_repo.rows_between(since) if self.security_repo else []
        por_tipo: dict[str, dict] = defaultdict(
            lambda: {"eventos": 0, "ultimo": None}
        )
        for evento in eventos:
            dados = por_tipo[evento.kind]
            dados["eventos"] += 1
            if dados["ultimo"] is None or evento.created_at > dados["ultimo"]:
                dados["ultimo"] = evento.created_at

        return LlmopsGuardrails(
            periodo=range_key,
            bloqueios=sum(1 for row in rows if row.status == "guardrail_blocked"),
            retries_formato=sum(1 for row in rows if row.status == "format_retry"),
            fallback_prosa=sum(1 for row in rows if row.status == "prose_fallback"),
            violacoes=[
                GuardrailRow(kind=kind, eventos=total)
                for kind, total in sorted(
                    violacoes.items(), key=lambda item: item[1], reverse=True
                )
            ],
            eventos=[
                SecurityRow(kind=kind, eventos=dados["eventos"], ultimo=dados["ultimo"])
                for kind, dados in sorted(
                    por_tipo.items(), key=lambda item: item[1]["eventos"], reverse=True
                )
            ],
            total_eventos=len(eventos),
            ultimos=[
                SecurityItem(
                    created_at=evento.created_at,
                    kind=evento.kind,
                    route=evento.route,
                    request_id=evento.request_id,
                    detail=evento.detail,
                )
                for evento in eventos[:10]
            ],
        )

    # ── Alertas ─────────────────────────────────────────────────────
    def alerts(self, range_key: str) -> LlmopsAlerts:
        """Regras sobre as métricas do período (nada é gravado: é leitura).

        Alerta que nasce de limiar é barato e auditável — e o painel não
        precisa de serviço de mensageria para dizer "o teto está a 80%".
        """
        alertas: list[LlmopsAlert] = []

        if self.budget is not None:
            orcamento = self.budget.snapshot()
            if orcamento["ativo"] and orcamento["limite_usd"] > 0:
                usado = orcamento["gasto_hoje_usd"] / orcamento["limite_usd"]
                if usado >= 1:
                    alertas.append(
                        LlmopsAlert(
                            kind="budget_exceeded",
                            severity="critico",
                            titulo="Teto diário de gasto atingido",
                            detalhe=(
                                f"Gasto de US$ {orcamento['gasto_hoje_usd']:.2f} no teto "
                                f"de US$ {orcamento['limite_usd']:.2f}. As chamadas de IA "
                                "estão barradas com 429 até a virada do dia."
                            ),
                            valor=usado,
                        )
                    )
                elif usado >= ALERT_BUDGET_WARN:
                    alertas.append(
                        LlmopsAlert(
                            kind="budget_near_limit",
                            severity="aviso",
                            titulo="Teto diário de gasto quase no fim",
                            detalhe=(
                                f"{usado * 100:.0f}% do teto de "
                                f"US$ {orcamento['limite_usd']:.2f} já foi usado hoje."
                            ),
                            valor=usado,
                        )
                    )

        since = self.since(range_key)
        rows = self.repo.rows_between(since)
        total = len(rows)

        if total >= ALERT_MIN_CALLS:
            erros = sum(1 for row in rows if row.status in ERROR_STATUSES)
            taxa = erros / total
            if taxa >= ALERT_ERROR_CRIT:
                alertas.append(
                    LlmopsAlert(
                        kind="error_rate",
                        severity="critico",
                        titulo="Taxa de erro da IA alta",
                        detalhe=f"{erros} de {total} chamadas falharam no período.",
                        valor=taxa,
                    )
                )
            elif taxa >= ALERT_ERROR_WARN:
                alertas.append(
                    LlmopsAlert(
                        kind="error_rate",
                        severity="aviso",
                        titulo="Taxa de erro da IA acima do normal",
                        detalhe=f"{erros} de {total} chamadas falharam no período.",
                        valor=taxa,
                    )
                )

            bloqueios = sum(1 for row in rows if row.status == "guardrail_blocked")
            taxa_bloqueio = bloqueios / total
            if bloqueios and taxa_bloqueio >= ALERT_GUARDRAIL_WARN:
                alertas.append(
                    LlmopsAlert(
                        kind="guardrail_blocked",
                        severity="aviso",
                        titulo="Guardrail bloqueando muitas respostas",
                        detalhe=(
                            f"{bloqueios} de {total} chamadas foram barradas pelo "
                            "guardrail de preço no período."
                        ),
                        valor=taxa_bloqueio,
                    )
                )

        if self.security_repo is not None:
            por_tipo: dict[str, int] = defaultdict(int)
            for evento in self.security_repo.rows_between(since):
                por_tipo[evento.kind] += 1
            if por_tipo["rate_limited"] >= ALERT_RATE_LIMITED:
                alertas.append(
                    LlmopsAlert(
                        kind="rate_limited",
                        severity="aviso",
                        titulo="Muitas requisições barradas pelo rate limit",
                        detalhe=(
                            f"{por_tipo['rate_limited']} requisições barradas no "
                            "período — pode ser abuso ou um cliente em loop."
                        ),
                        valor=float(por_tipo["rate_limited"]),
                    )
                )
            if por_tipo["login_failed"] >= ALERT_LOGIN_FAILED:
                alertas.append(
                    LlmopsAlert(
                        kind="login_failed",
                        severity="aviso",
                        titulo="Tentativas de login falhando em sequência",
                        detalhe=(
                            f"{por_tipo['login_failed']} falhas de login no período — "
                            "possível ataque de força bruta."
                        ),
                        valor=float(por_tipo["login_failed"]),
                    )
                )

        return LlmopsAlerts(periodo=range_key, alertas=alertas)

    # ── Requisições ─────────────────────────────────────────────────
    def calls(
        self,
        range_key: str,
        feature: str | None = None,
        status: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> LlmopsCallsPage:
        since = self.since(range_key)
        itens, total = self.repo.list_calls(
            since,
            feature=feature,
            status=status,
            offset=(page - 1) * page_size,
            limit=page_size,
        )
        return LlmopsCallsPage(
            total=total,
            page=page,
            page_size=page_size,
            itens=[_as_call(row) for row in itens],
        )
