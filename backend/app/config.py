"""Configurações centralizadas via variáveis de ambiente."""
from pydantic import model_validator
from pydantic_settings import BaseSettings

# Segredos conhecidos de exemplo — nunca podem valer em produção.
_WEAK_SECRET_KEYS = {
    "",
    "dev-secret-key-change-me",
    "your-256-bit-secret-key-change-in-production",
    "changeme",
    "secret",
    "secret-key",
}

_NON_PRODUCTION_ENVIRONMENTS = {"development", "dev", "local", "test", "testing"}


class Settings(BaseSettings):
    """Carrega secrets exclusivamente de variáveis de ambiente / .env."""

    # ── Banco ────────────────────────────────────────────────────
    db_host: str = "localhost"
    db_port: int = 5432
    db_user: str = "postgres"
    db_password: str = "postgres"
    db_name: str = "syslink"

    # ── App ──────────────────────────────────────────────────────
    secret_key: str = "dev-secret-key-change-me"
    environment: str = "development"
    log_level: str = "INFO"
    sentry_dsn: str = ""

    # ── LLMOps (telemetria de IA) ───────────────────────────────
    # Guardar prompt/resposta em `ai_calls` dobra a PII no banco (LGPD).
    # Desligado por padrão: só ligue em dev/depuração. Quando ligado, o
    # trecho é truncado e passa pelo mesmo redactor do log.
    llmops_store_prompts: bool = False
    llmops_preview_chars: int = 2000
    # Teto diário de gasto com IA por usuário, em US$ (chamadas de LLM +
    # resultados Apify + buscas Tavily). 0 (ou negativo) desativa o teto.
    # O corte acontece ANTES da chamada: passou do teto, a rota responde 429.
    llmops_daily_budget_usd: float = 0.0
    # Retenção do histórico de chamadas (LGPD): a purga apaga `ai_calls`
    # mais antigas que isto no startup. 0 desativa a purga.
    llmops_retention_days: int = 90

    # ── Observabilidade opcional ────────────────────────────────
    # Sentry: basta o DSN (o SDK já é dependência).
    sentry_traces_sample_rate: float = 0.0
    # OpenTelemetry via OTLP/HTTP (Langfuse Cloud, Collector, Phoenix…).
    # Vazio = trace parse desligado; a tela `/llmops` não depende disto.
    otel_exporter_otlp_endpoint: str = ""
    # Headers do OTLP, no formato "chave=valor,chave2=valor2" (o Langfuse
    # usa `Authorization=Basic <base64 de public:secret>`).
    otel_exporter_otlp_headers: str = ""
    otel_service_name: str = "syslink"

    # ── Segurança HTTP ──────────────────────────────────────────
    # Origens liberadas no CORS (vírgula). Em produção, aponte só para o
    # domínio real do frontend — nunca para localhost.
    cors_origins: str = (
        "http://localhost:3000,http://127.0.0.1:3000,"
        "http://localhost:3001,http://127.0.0.1:3001"
    )
    # Swagger/OpenAPI expõem o contrato inteiro da API. None = automático
    # (ligado em dev, desligado em produção); defina explicitamente se quiser.
    enable_docs: bool | None = None

    # ── IA / OpenRouter ──────────────────────────────────────────
    openrouter_api_key: str = ""
    ai_model: str = "nvidia/nemotron-3.5-lightning:free"
    ai_chat_model: str = "nvidia/nemotron-3.5-lightning:free"

    # ── Assistente conversacional (tool use) ────────────────────
    # Mesmo provedor do copiloto (OpenRouter, OpenAI-compatible), com modelo
    # próprio: o assistente precisa de tool calling. O padrão é um `:free`
    # (custo 0); o provedor pode treinar nos dados, o que é aceito aqui.
    ai_assistant_base_url: str = "https://openrouter.ai/api/v1"
    # Vazio = usa `OPENROUTER_API_KEY` (mesma conta do copiloto).
    ai_assistant_api_key: str = ""
    ai_assistant_model: str = "nvidia/nemotron-3.5-lightning:free"
    # Teto de idas e voltas com o modelo (uma pergunta típica resolve em 1–2).
    ai_assistant_max_rounds: int = 4
    # Retenção das conversas do assistente (LGPD): 0 desativa a purga.
    assistant_retention_days: int = 90

    # ── Embeddings (RAG sobre a base de leads) ───────────────────
    # Qualquer API compatível com POST /embeddings do OpenAI. Sem chave,
    # o RAG continua funcionando só com a busca lexical.
    embedding_api_key: str = ""
    embedding_base_url: str = "https://api.openai.com/v1"
    embedding_model: str = "text-embedding-3-small"
    # Precisa bater com a coluna vector(N). Trocar exige reindexar a base.
    embedding_dimensions: int = 1536
    embedding_timeout_seconds: int = 20
    # Quantas mensagens do histórico entram no prompt do assistente.
    assistant_history_messages: int = 12

    # ── Apify (scraping Instagram) ───────────────────────────────
    apify_api_token: str = ""
    apify_actor_id: str = "apify/instagram-search-scraper"

    # ── Tavily (busca web de perfis do Instagram) ────────────────
    # Roda em paralelo com a Apify no Escavador; sem chave a busca
    # continua só com a Apify.
    tavily_api_key: str = ""

    # ── Cota do Escavador ────────────────────────────────────────
    # Máximo de perfis escavados por usuário por dia (calendário BRT).
    # 0 (ou negativo) desativa a cota.
    excavate_daily_profile_limit: int = 50

    # ── Resend (envio de e-mails) ────────────────────────────────
    resend_api_key: str = ""
    resend_from: str = ""

    # ── Frontend (links nos e-mails de verificação/recuperação) ───
    frontend_url: str = "http://localhost:3000"

    # ── Rate limit (janela deslizante de 60s, in-memory) ─────────
    # 0 (ou negativo) desativa o limite correspondente.
    rate_limit_auth_per_minute: int = 5      # por IP nos endpoints públicos de auth
    rate_limit_user_per_minute: int = 100    # por user_id nas rotas autenticadas
    # True só atrás de proxy confiável (X-Forwarded-For). Sem proxy,
    # manter False: sem isso qualquer cliente forjaria o IP.
    trust_proxy_headers: bool = False

    @property
    def assistant_api_key(self) -> str:
        """Chave do assistente: a própria, se definida; senão a da OpenRouter.

        Uma conta só atende copiloto e assistente: exigir uma segunda chave
        para a mesma API não protege nada.
        """
        return self.ai_assistant_api_key or self.openrouter_api_key

    @property
    def database_url(self) -> str:
        return (
            f"postgresql+psycopg2://{self.db_user}:{self.db_password}"
            f"@{self.db_host}:{self.db_port}/{self.db_name}"
        )

    @property
    def cors_origin_list(self) -> list[str]:
        return [item.strip() for item in self.cors_origins.split(",") if item.strip()]

    @property
    def is_production(self) -> bool:
        return self.environment.strip().lower() not in _NON_PRODUCTION_ENVIRONMENTS

    @property
    def docs_enabled(self) -> bool:
        """Docs ligadas em dev, desligadas em produção (a menos que explícito)."""
        return (not self.is_production) if self.enable_docs is None else self.enable_docs

    @model_validator(mode="after")
    def _reject_weak_secret_in_production(self) -> "Settings":
        """Falha rápido: subir produção com SECRET_KEY de exemplo forjaria JWT.

        Sem isto, o default do repositório assinaria todas as sessões em
        produção e qualquer pessoa que leu o código poderia gerar um token.
        """
        if self.is_production:
            weak = (
                self.secret_key.strip().lower() in _WEAK_SECRET_KEYS
                or len(self.secret_key.strip()) < 32
            )
            if weak:
                raise ValueError(
                    "SECRET_KEY insegura: defina um segredo aleatório com pelo "
                    "menos 32 caracteres antes de rodar com ENVIRONMENT de produção."
                )
        return self

    model_config = {
        "env_file": ".env",
        "extra": "forbid",
    }


settings = Settings()
