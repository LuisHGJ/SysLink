"""Repository dos custos — LLM (`ai_calls`) e ferramentas (`external_costs`).

Um único módulo para a pergunta "quanto este usuário gastou", porque a
mesma leitura serve a dois consumidores: a aba de Custos (detalhe por
provedor) e o teto diário (só o total). Antes eram dois repositories com
o mesmo `__init__`, o mesmo filtro por `user_id` e o mesmo tratamento de
falha — a única diferença era a query.

Regra de ouro: telemetria acessória nunca derruba o produto. Falha ao
gravar ou ao somar vira warning e a chamada/busca segue.
"""
from datetime import datetime
from decimal import Decimal

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.logging_config import get_logger
from app.models.ai_call_model import AiCall
from app.models.external_cost_model import ExternalCost

logger = get_logger(__name__)

# Colunas da leitura de detalhe (previews TEXT ficam de fora).
_EXTERNAL_COLUMNS = (
    ExternalCost.provider,
    ExternalCost.units,
    ExternalCost.unit_kind,
    ExternalCost.cost_usd,
)


class CostRepository:
    def __init__(self, db: Session, user_id: int | None = None):
        self.db = db
        self.user_id = user_id

    def _rollback(self) -> None:
        try:
            self.db.rollback()
        except Exception:  # pragma: no cover — sessão já inutilizável
            pass

    def record(
        self,
        *,
        provider: str,
        units: int,
        unit_kind: str,
        cost_usd: Decimal | float,
        request_id: str | None = None,
        batch_id: str | None = None,
    ) -> ExternalCost | None:
        """Grava o consumo de uma ferramenta. None se a gravação falhar."""
        try:
            row = ExternalCost(
                user_id=self.user_id,
                provider=provider,
                units=units,
                unit_kind=unit_kind,
                cost_usd=Decimal(str(cost_usd)),
                request_id=request_id,
                batch_id=batch_id,
            )
            self.db.add(row)
            self.db.commit()
            self.db.refresh(row)
            return row
        except Exception as exc:  # noqa: BLE001 — telemetria não derruba nada
            logger.warning(
                "external_cost_persist_failed", provider=provider, error=str(exc)
            )
            self._rollback()
            return None

    def external_rows(self, since: datetime):
        """Consumo de Apify/Tavily do usuário desde `since` (uma linha por evento).

        Sem `created_at` na seleção: a agregação é por provedor, então a
        ordem das linhas não muda o resultado.
        """
        return (
            self.db.query(ExternalCost)
            .filter(
                ExternalCost.user_id == self.user_id,
                ExternalCost.created_at >= since,
            )
            .with_entities(*_EXTERNAL_COLUMNS)
            .all()
        )

    def _sum(self, modelo, since: datetime) -> float:
        valor = (
            self.db.query(func.coalesce(func.sum(modelo.cost_usd), 0))
            .filter(modelo.user_id == self.user_id, modelo.created_at >= since)
            .scalar()
        )
        return float(valor or 0)

    def spent_since(self, since: datetime) -> float:
        """Gasto total (LLM + ferramentas) do usuário desde `since`.

        Falha de leitura devolve 0 e loga: bloquear a IA porque a soma de
        custo falhou seria transformar telemetria em indisponibilidade.
        """
        try:
            return self._sum(AiCall, since) + self._sum(ExternalCost, since)
        except Exception as exc:  # noqa: BLE001 — leitura de custo é acessória
            logger.warning("budget_read_failed", user_id=self.user_id, error=str(exc))
            self._rollback()
            return 0.0
