"""Logging estruturado (JSON) com redação de PII.

Duas camadas de redação:
- `RedactionFilter` (stdlib logging) para logs de bibliotecas;
- `redact_pii` (processor do structlog) para TUDO que passa pelo structlog —
  sem ele, os logs da aplicação (que usam PrintLogger, não o handler
  stdlib) escapariam do filtro e vazariam e-mail/token/senha.
"""
import logging
import re
import sys

import structlog

from app.config import settings


class RedactionFilter(logging.Filter):
    """Remove PII e credenciais do log (camada stdlib)."""

    PATTERNS = {
        "email": r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b",
        "cpf": r"\d{3}\.\d{3}\.\d{3}-\d{2}",
        "token": r"(Bearer|token)[\s:]+[A-Za-z0-9._-]+",
        # Exige `=` ou `:` para não redigir a palavra "password" em prosa.
        "password": r"(?i)\b(password|pwd)\s*[=:]\s*[^\s,}]+",
    }

    def filter(self, record: logging.LogRecord) -> bool:
        message = str(record.msg)
        for key, pattern in self.PATTERNS.items():
            message = re.sub(
                pattern, f"[REDACTED_{key.upper()}]", message, flags=re.IGNORECASE
            )
        record.msg = message
        return True


# Chaves cujo VALOR inteiro nunca deve aparecer no log.
_SENSITIVE_KEYS = {
    "password",
    "senha",
    "pwd",
    "password_hash",
    "token",
    "access_token",
    "refresh_token",
    "verification_token",
    "reset_token",
    "authorization",
    "api_key",
    "apikey",
    "secret",
    "secret_key",
    "resend_api_key",
    "openrouter_api_key",
    "apify_api_token",
    "tavily_api_key",
}


def _redact_text(value: str) -> str:
    for key, pattern in RedactionFilter.PATTERNS.items():
        value = re.sub(
            pattern, f"[REDACTED_{key.upper()}]", value, flags=re.IGNORECASE
        )
    return value


def redact_text(value: str) -> str:
    """Redação de PII em texto livre (mesmos padrões do log).

    Usado fora do pipeline do structlog — ex.: o preview de prompt gravado
    em `ai_calls` passa por aqui antes de ir para o banco.
    """
    return _redact_text(value)


def _redact(value, key: str = ""):
    """Redige recursivamente valores de strings e chaves sensíveis."""
    if isinstance(value, str):
        if key.lower() in _SENSITIVE_KEYS:
            return "[REDACTED]"
        return _redact_text(value)
    if isinstance(value, dict):
        return {k: _redact(v, str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_redact(item) for item in value]
    return value


def redact_pii(logger, method_name, event_dict: dict) -> dict:
    """Processor do structlog: aplica a redação antes do JSONRenderer."""
    return _redact(event_dict)


def setup_logging() -> None:
    """Configura structlog + JSON, com redação de PII."""
    logging.basicConfig(
        format="%(message)s",
        stream=sys.stdout,
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
    )

    # Filtro de redação em todos os handlers
    for handler in logging.getLogger().handlers:
        handler.addFilter(RedactionFilter())

    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            structlog.processors.TimeStamper(fmt="iso"),
            # Redação por último, antes de serializar: vale para mensagem,
            # stack trace e qualquer campo do evento.
            redact_pii,
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(
            getattr(logging, settings.log_level.upper(), logging.INFO)
        ),
        context_class=dict,
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=True,
    )


def get_logger(name: str) -> structlog.stdlib.BoundLogger:
    """Retorna um logger estruturado."""
    return structlog.get_logger(name)
