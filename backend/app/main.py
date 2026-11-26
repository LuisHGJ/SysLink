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


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Cria tabelas no startup (substituir por Alembic em produção)."""
    try:
        Base.metadata.create_all(bind=engine)
        _ensure_lead_user_column()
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
    description="API do SysLink — gestão de leads e funil de vendas.",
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

app.include_router(auth_router)
app.include_router(leads_router)
app.include_router(excavator_router)
