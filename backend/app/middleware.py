"""Middleware de request ID, limite de corpo e headers de segurança."""
import re
import time
import uuid

from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from structlog.contextvars import bind_contextvars, clear_contextvars

from app.config import settings
from app.logging_config import get_logger

logger = get_logger(__name__)

# Só aceita um request id "de verdade": evita injeção de log/quebra de
# header quando o cliente manda quebras de linha ou conteúdo arbitrário.
_REQUEST_ID_RE = re.compile(r"[A-Za-z0-9._-]{1,128}")

# Teto de corpo por requisição (1 MiB). JSON da API nunca chega perto
# disso; sem limite, um POST gigante consome memória do processo.
MAX_BODY_BYTES = 1_048_576


# Respostas curtas (400/413) não passam pelo trecho que aplica os headers
# ao final do dispatch — elas já saem com o conjunto completo.
_BASE_SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cache-Control": "no-store",
}


def _problem(status: int, title: str, detail: str) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={
            "type": f"https://syslink.com/errors/{status}",
            "title": title,
            "status": status,
            "detail": detail,
        },
        media_type="application/problem+json",
        headers=dict(_BASE_SECURITY_HEADERS),
    )


class RequestIDMiddleware(BaseHTTPMiddleware):
    """Adiciona request_id único a cada request e loga início/fim."""

    async def dispatch(self, request: Request, call_next):
        raw_id = request.headers.get("x-request-id", "")
        request_id = raw_id if _REQUEST_ID_RE.fullmatch(raw_id) else str(uuid.uuid4())
        request.state.request_id = request_id
        # Amarra o id no contexto do structlog: TODA linha de log da request
        # (inclusive as do service de IA) passa a carregar o request_id sem
        # ter que repassá-lo por parâmetro. É o que liga a chamada em
        # `ai_calls` ao log e ao problem+json.
        bind_contextvars(request_id=request_id)
        start = time.time()

        logger.info(
            "request_start",
            method=request.method,
            path=request.url.path,
        )

        try:
            response = await call_next(request)

            duration_ms = round((time.time() - start) * 1000, 2)
            logger.info(
                "request_end",
                status=response.status_code,
                duration_ms=duration_ms,
            )

            response.headers["x-request-id"] = request_id
            return response
        finally:
            # Contexto é por task: limpar evita vazar id entre requests.
            clear_contextvars()


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Headers de segurança + limite de corpo em TODAS as respostas.

    - `nosniff`: o navegador não "adivinha" o tipo do conteúdo.
    - `X-Frame-Options`: a API não pode ser embutida em iframe (clickjacking).
    - `no-store` nas rotas `/api/*`: resposta com dado de usuário não fica
      no cache do navegador/proxy.
    - HSTS só quando o tráfego é HTTPS (ou produção) — nunca em dev HTTP.
    """

    async def dispatch(self, request: Request, call_next):
        content_length = request.headers.get("content-length")
        if content_length:
            try:
                too_large = int(content_length) > MAX_BODY_BYTES
            except ValueError:
                return _problem(400, "Bad Request", "Content-Length inválido.")
            if too_large:
                return _problem(
                    413,
                    "Payload Too Large",
                    "Corpo da requisição acima do limite permitido.",
                )

        response = await call_next(request)

        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault(
            "Permissions-Policy", "camera=(), microphone=(), geolocation=()"
        )
        response.headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
        if request.url.path.startswith("/api/"):
            response.headers.setdefault("Cache-Control", "no-store")
        if request.url.scheme == "https" or settings.is_production:
            response.headers.setdefault(
                "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
            )
        return response
