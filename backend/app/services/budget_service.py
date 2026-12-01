"""Service do teto diário de gasto com IA (por usuário).

Espelha o `QuotaService`: janela de calendário em BRT (mesma virada da
cota de perfis, para o usuário não ter dois "dias" diferentes na tela) e
`limite <= 0` desativa o teto.

`check()` é chamado ANTES de cada chamada de LLM. Orçamento só se protege
antes do gasto — avisar depois é relatório, não controle.
"""
from datetime import UTC, datetime, time, timedelta

from app.config import settings
from app.exceptions import BudgetExceededError
from app.repositories.cost_repository import CostRepository
from app.services.quota_service import BRT


class BudgetService:
    def __init__(self, repo: CostRepository):
        self.repo = repo

    @property
    def limit(self) -> float:
        return settings.llmops_daily_budget_usd

    @property
    def active(self) -> bool:
        """False com limite <= 0 (escape hatch, igual ao rate limit)."""
        return self.limit > 0

    @staticmethod
    def now() -> datetime:
        return datetime.now(BRT)

    def day_start(self) -> datetime:
        """Meia-noite BRT em UTC naive — o formato que o banco grava."""
        meia_noite = datetime.combine(self.now().date(), time.min, tzinfo=BRT)
        return meia_noite.astimezone(UTC).replace(tzinfo=None)

    def spent_today(self) -> float:
        if not self.active:
            return 0.0
        return round(self.repo.spent_since(self.day_start()), 8)

    def _next_reset(self) -> datetime:
        now = self.now()
        return datetime.combine(now.date() + timedelta(days=1), time.min, tzinfo=BRT)

    def seconds_until_reset(self) -> int:
        """Segundos até a meia-noite BRT (>= 1) — vira header Retry-After."""
        return max(1, int((self._next_reset() - self.now()).total_seconds()))

    def reset_at(self) -> str:
        return self._next_reset().isoformat()

    def check(self) -> None:
        """Levanta `BudgetExceededError` (429) quando o teto já foi atingido."""
        if not self.active:
            return
        gasto = self.spent_today()
        if gasto >= self.limit:
            raise BudgetExceededError(
                self.seconds_until_reset(), self.limit, gasto
            )

    def snapshot(self) -> dict:
        """Estado do teto para a aba de Custos."""
        if not self.active:
            return {
                "ativo": False,
                "limite_usd": 0.0,
                "gasto_hoje_usd": 0.0,
                "restante_usd": 0.0,
                "renova_em": None,
            }
        gasto = self.spent_today()
        return {
            "ativo": True,
            "limite_usd": round(self.limit, 8),
            "gasto_hoje_usd": gasto,
            "restante_usd": max(0.0, round(self.limit - gasto, 8)),
            "renova_em": self.reset_at(),
        }
