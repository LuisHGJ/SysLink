"""Repository da telemetria de IA — acesso a dados via SQLAlchemy.

Duas responsabilidades:
1. gravar/atualizar `ai_calls` (nunca pode derrubar a chamada de IA: falha
   de telemetria é log de warning, não exceção para o usuário);
2. resolver o preço do modelo (tabela `llm_prices`, com fallback nos
   defaults de `llm_pricing`).

O rollback em caso de erro é seguro porque todo repository do projeto
comita imediatamente — no ponto em que a telemetria grava não existe
transação pendente de outra regra de negócio.
"""
from sqlalchemy.orm import Session

from app.logging_config import get_logger
from app.models.ai_call_model import AiCall
from app.models.llm_price_model import LlmPrice
from app.services.llm_pricing import DEFAULT_PRICES, Price, default_price

logger = get_logger(__name__)


# Metadado de origem dos preços default (a coluna é só informativa).
def _default_provider(model: str) -> str:
    return "openai" if model.startswith("text-embedding") else "openrouter"


class AiCallRepository:
    """Grava e consulta chamadas de IA do usuário autenticado."""

    def __init__(self, db: Session, user_id: int | None = None):
        self.db = db
        self.user_id = user_id

    def create(self, **campos) -> AiCall | None:
        """Persiste uma chamada. Devolve None se a gravação falhar."""
        try:
            row = AiCall(user_id=self.user_id, **campos)
            self.db.add(row)
            self.db.commit()
            self.db.refresh(row)
            return row
        except Exception as exc:  # noqa: BLE001 — telemetria não derruba nada
            logger.warning("ai_call_persist_failed", error=str(exc))
            try:
                self.db.rollback()
            except Exception:  # pragma: no cover — sessão já inutilizável
                pass
            return None

    def mark(self, call_id: int | None, *, status: str | None = None, guardrail: str | None = None) -> None:
        """Atualiza o status de uma chamada já gravada (retry, guardrail…).

        `status` conta a história da chamada: `ok` → `format_retry` →
        `guardrail_blocked`. Sem isso a taxa de bloqueio do painel ficaria
        sempre em zero.
        """
        if call_id is None:
            return
        try:
            row = self.db.get(AiCall, call_id)
            if row is None:
                return
            if status is not None:
                row.status = status
            if guardrail is not None:
                row.guardrail = guardrail
            self.db.commit()
        except Exception as exc:  # noqa: BLE001 — telemetria não derruba nada
            logger.warning("ai_call_mark_failed", call_id=call_id, error=str(exc))
            try:
                self.db.rollback()
            except Exception:  # pragma: no cover
                pass

    def purge_before(self, cutoff) -> int:
        """Apaga chamadas anteriores a `cutoff` e devolve quantas saíram.

        Retenção é regra de LGPD, não otimização: uma linha por chamada
        com preview opcional é dado que não precisa existir para sempre.
        Falha de purga nunca derruba o startup (devolve 0 e loga).
        """
        try:
            apagadas = (
                self.db.query(AiCall)
                .filter(AiCall.created_at < cutoff)
                .delete(synchronize_session=False)
            )
            self.db.commit()
            return apagadas
        except Exception as exc:  # noqa: BLE001 — purga é acessória
            logger.warning("ai_calls_purge_failed", error=str(exc))
            try:
                self.db.rollback()
            except Exception:  # pragma: no cover
                pass
            return 0

    def price_for(self, model: str) -> Price | None:
        """Preço vigente do modelo (tabela primeiro, default depois)."""
        try:
            row = (
                self.db.query(LlmPrice)
                .filter(LlmPrice.model == model)
                .order_by(LlmPrice.id.desc())
                .first()
            )
        except Exception as exc:  # noqa: BLE001 — preço é acessório
            logger.warning("llm_price_lookup_failed", model=model, error=str(exc))
            row = None
        if row is not None:
            return Price(float(row.usd_per_1m_in), float(row.usd_per_1m_out))
        return default_price(model)


def seed_default_prices(db: Session) -> int:
    """Cria as linhas de preço que ainda não existem (idempotente).

    Roda no startup para a tabela nunca nascer vazia: sem preço, a aba de
    Custos mostraria tudo zero sem explicar por quê.
    """
    existentes = {row.model for row in db.query(LlmPrice).all()}
    novos = [
        LlmPrice(
            provider=_default_provider(model),
            model=model,
            usd_per_1m_in=price.in_per_1m,
            usd_per_1m_out=price.out_per_1m,
        )
        for model, price in DEFAULT_PRICES.items()
        if model not in existentes
    ]
    if novos:
        db.add_all(novos)
        db.commit()
    return len(novos)
