"""Ponto de entrada da aplicação FastAPI."""
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text

from app.config import settings
from app.database import Base, engine
from app.error_handlers import register_error_handlers
from app.logging_config import get_logger, setup_logging
from app.middleware import RequestIDMiddleware, SecurityHeadersMiddleware
from app.models.lead_chunk_model import set_vector_available
from app.observability import setup_observability
from app.repositories.ai_call_repository import seed_default_prices
from app.services.excavator_service import close_http_client

logger = get_logger(__name__)


def _ensure_lead_user_column() -> None:
    """Migração leve (create_all não altera tabelas existentes).

    Em bancos dev criados ANTES do multi-usuário, adiciona leads.user_id.
    Linhas antigas ficam com user_id NULL e não aparecem em nenhuma
    listagem (a query filtra por usuário) — backfill manual se quiser
    resgatá-las: UPDATE leads SET user_id = <id>;
    """
    if engine.dialect.name != "postgresql":
        return  # testes usam SQLite em memória (tabela nova, já com a coluna)
    with engine.begin() as conn:
        conn.execute(
            text(
                "ALTER TABLE leads ADD COLUMN IF NOT EXISTS user_id "
                "INTEGER REFERENCES users(id)"
            )
        )


def _ensure_message_raciocinio_column() -> None:
    """Migração leve do histórico: `messages.raciocinio` (guarda o raciocínio da IA).

    Tabela criada numa versão anterior não ganha coluna nova pelo
    `create_all` — sem este ALTER, uma base dev antiga quebraria a
    leitura da conversa com `OperationalError`.
    """
    if engine.dialect.name != "postgresql":
        return
    with engine.begin() as conn:
        conn.execute(
            text("ALTER TABLE messages ADD COLUMN IF NOT EXISTS raciocinio TEXT")
        )


def _ensure_message_call_id_column() -> None:
    """Migração leve: `messages.call_id` (liga a sugestão à chamada de IA).

    Sem esta coluna, as mensagens salvas antes da fase 3 do LLMOps voltam
    sem `call_id` — e a sugestão recarregada perde o 👍/👎.
    """
    if engine.dialect.name != "postgresql":
        return
    with engine.begin() as conn:
        conn.execute(
            text("ALTER TABLE messages ADD COLUMN IF NOT EXISTS call_id INTEGER")
        )


def _enable_pgvector() -> None:
    """`CREATE EXTENSION vector` — precisa rodar ANTES do `create_all`.

    A coluna `lead_chunks.embedding` só vira `vector(N)` de verdade se a
    extensão existir no momento do DDL. Se falhar (imagem sem pgvector,
    usuário sem permissão), seguimos com a coluna TEXT e busca lexical:
    derrubar a API por causa do RAG seria desproporcional.
    """
    if engine.dialect.name != "postgresql":
        return  # SQLite (testes): vetor serializado em JSON + cosseno em Python
    try:
        with engine.begin() as conn:
            conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        set_vector_available(True)
        logger.info("pgvector_enabled")
    except Exception as exc:  # noqa: BLE001
        logger.warning("pgvector_unavailable", error=str(exc))


def _seed_llm_prices() -> None:
    """Semeia `llm_prices` com os defaults (idempotente).

    A sessão é criada AQUI, ligada ao `engine` do módulo (`main.engine`),
    porque a suíte de testes troca esse global pelo SQLite em memória —
    usar o `SessionLocal` de `database.py` abriria conexão com o Postgres
    de verdade.
    """
    from sqlalchemy.orm import sessionmaker

    sessao = sessionmaker(bind=engine)()
    try:
        criados = seed_default_prices(sessao)
        if criados:
            logger.info("llm_prices_seeded", criados=criados)
    finally:
        sessao.close()


def _purge_old_ai_calls() -> None:
    """Retenção do histórico de chamadas (LGPD): apaga o que venceu.

    `ai_calls` guarda prompt/resposta quando `LLMOPS_STORE_PROMPTS` está
    ligado e, mesmo desligado, acumula uma linha por chamada. 0 desativa.
    A purga roda no startup e nunca derruba a API (falha vira warning).
    """
    if settings.llmops_retention_days <= 0:
        return
    from datetime import UTC, datetime, timedelta
    from sqlalchemy.orm import sessionmaker

    from app.repositories.ai_call_repository import AiCallRepository

    limite = datetime.now(UTC).replace(tzinfo=None) - timedelta(
        days=settings.llmops_retention_days
    )
    sessao = sessionmaker(bind=engine)()
    try:
        apagadas = AiCallRepository(sessao).purge_before(limite)
        if apagadas:
            logger.info("ai_calls_purged", apagadas=apagadas)
    finally:
        sessao.close()


def _purge_old_assistant_threads() -> None:
    """Retenção das conversas do assistente (LGPD).

    Conversa com o assistente pode conter recorte de lead e de conversa;
    guardar para sempre não é necessário para a feature funcionar. Roda no
    startup e nunca derruba a API.
    """
    if settings.assistant_retention_days <= 0:
        return
    from datetime import UTC, datetime, timedelta
    from sqlalchemy.orm import sessionmaker

    from app.repositories.assistant_repository import AssistantRepository

    limite = datetime.now(UTC).replace(tzinfo=None) - timedelta(
        days=settings.assistant_retention_days
    )
    sessao = sessionmaker(bind=engine)()
    try:
        apagadas = AssistantRepository(sessao).purge_before(limite)
        if apagadas:
            logger.info("assistant_threads_purged", apagadas=apagadas)
    finally:
        sessao.close()


def _ensure_rag_indexes() -> None:
    """Índices do RAG: HNSW (cosseno) + GIN de full-text em português.

    Sem eles a busca funciona, mas varre a tabela inteira (O(n)): o HNSW
    dá busca aproximada em O(log n) e o GIN evita recalcular o tsvector.
    """
    statements = (
        # HNSW: grafo de vizinhos aproximados sobre distância de cosseno.
        "CREATE INDEX IF NOT EXISTS ix_lead_chunks_embedding_hnsw "
        "ON lead_chunks USING hnsw (embedding vector_cosine_ops)",
        # GIN sobre o tsvector: é o índice que o @@ da busca lexical usa.
        "CREATE INDEX IF NOT EXISTS ix_lead_chunks_content_fts "
        "ON lead_chunks USING gin (to_tsvector('portuguese', content))",
    )
    if engine.dialect.name != "postgresql":
        return
    for statement in statements:
        try:
            with engine.begin() as conn:
                conn.execute(text(statement))
        except Exception as exc:  # noqa: BLE001 — índice é otimização
            logger.warning("rag_index_failed", sql=statement[:60], error=str(exc))


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Cria tabelas no startup (substituir por Alembic em produção)."""
    try:
        # Extensão antes do DDL: define se a coluna de embedding nasce
        # como `vector(N)` (Postgres) ou TEXT/JSON (demais casos).
        _enable_pgvector()
        Base.metadata.create_all(bind=engine)
        _ensure_lead_user_column()
        _ensure_message_raciocinio_column()
        _ensure_message_call_id_column()
        _ensure_rag_indexes()
        _seed_llm_prices()
        _purge_old_ai_calls()
        _purge_old_assistant_threads()
    except Exception as exc:
        # Em testes o banco é SQLite override; em produção a causa fica no
        # log (engolir em silêncio esconderia o banco fora do ar).
        logger.warning("create_tables_skipped", error=str(exc))
    yield
    # Fecha o AsyncClient compartilhado do Escavador (httpx).
    await close_http_client()


app = FastAPI(
    title="SysLink API",
    version="0.1.0",
    description="API do SysLink. Gestão de leads e funil de vendas.",
    lifespan=lifespan,
    # Swagger/OpenAPI publicam o contrato inteiro da API: só em dev.
    docs_url="/docs" if settings.docs_enabled else None,
    redoc_url="/redoc" if settings.docs_enabled else None,
    openapi_url="/openapi.json" if settings.docs_enabled else None,
)

# ── Middleware ────────────────────────────────────────────────────
# Ordem (LIFO): o ÚLTIMO adicionado roda primeiro (outermost).
# RequestID é o outermost para que até respostas curtas (413) tenham id.
app.add_middleware(
    CORSMiddleware,
    # Origens configuráveis (CORS_ORIGINS): em produção só o domínio real.
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    # Lista explícita: `*` com credenciais amplia a superfície sem necessidade.
    allow_headers=["Authorization", "Content-Type", "X-Request-Id"],
)
app.add_middleware(SecurityHeadersMiddleware)
app.add_middleware(RequestIDMiddleware)

# ── Observabilidade (opcional: sem env var, é no-op) ─────────────
setup_observability(app)

# ── Handlers de erro ─────────────────────────────────────────────
register_error_handlers(app)

# ── Logging ──────────────────────────────────────────────────────
setup_logging()


@app.get("/health", tags=["health"])
async def health_check():
    """Health check da API."""
    return {"status": "ok", "environment": settings.environment}


# ── Rotas ─────────────────────────────────────────────────────────
from app.routes.auth import router as auth_router  # noqa: E402
from app.routes.leads import router as leads_router  # noqa: E402
from app.routes.excavator import router as excavator_router  # noqa: E402
from app.routes.settings import router as settings_router  # noqa: E402
from app.routes.messages import router as messages_router  # noqa: E402
from app.routes.rag import router as rag_router  # noqa: E402
from app.routes.llmops import router as llmops_router  # noqa: E402
from app.routes.assistant import router as assistant_router  # noqa: E402

app.include_router(auth_router)
app.include_router(leads_router)
app.include_router(excavator_router)
app.include_router(settings_router)
app.include_router(messages_router)
app.include_router(rag_router)
app.include_router(llmops_router)
app.include_router(assistant_router)
