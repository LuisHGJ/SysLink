"""Testes da fase 2 (resto) e da fase 4: guardrails, eventos de segurança,
alertas e retenção do histórico de chamadas.

Os eventos são gravados pelos MESMOS pontos que defendem a aplicação
(rate limit, token inválido, login errado, teto de gasto) — os testes
exercitam a rota de verdade e depois conferem a linha no banco.
"""
import asyncio
from datetime import timedelta

import pytest

from app.models.ai_call_model import AiCall
from app.models.security_event_model import SecurityEvent
from app.models.user_model import User
from app.repositories.ai_call_repository import AiCallRepository
from app.repositories.security_repository import SecurityRepository
from app.services.llmops_service import utcnow


def _user_id(db, email: str = "tester@syslink.com") -> int:
    return db.query(User).filter(User.email == email).one().id


def _call(db, user_id: int, *, minutos_atras: int = 5, **kwargs) -> AiCall:
    campos = {
        "feature": "copiloto",
        "provider": "openrouter",
        "model": "nvidia/nemotron-3.5-lightning:free",
        "status": "ok",
        "latency_ms": 800,
        "tokens_in": 10,
        "tokens_out": 5,
        "cost_usd": 0,
        "created_at": utcnow() - timedelta(minutes=minutos_atras),
    }
    campos.update(kwargs)
    row = AiCall(user_id=user_id, **campos)
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _event(db, user_id: int, kind: str, *, minutos_atras: int = 5) -> SecurityEvent:
    row = SecurityEvent(
        user_id=user_id,
        kind=kind,
        route="/api/v1/llmops/overview",
        request_id="req-123",
        detail="teste",
        created_at=utcnow() - timedelta(minutes=minutos_atras),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


class TestGuardrailsAuth:
    def test_guardrails_requires_auth(self, unauth_client):
        assert unauth_client.get("/api/v1/llmops/guardrails").status_code == 401

    def test_alerts_requires_auth(self, unauth_client):
        assert unauth_client.get("/api/v1/llmops/alerts").status_code == 401


class TestGuardrails:
    def test_periodo_vazio(self, client):
        corpo = client.get("/api/v1/llmops/guardrails").json()

        assert corpo["bloqueios"] == 0
        assert corpo["retries_formato"] == 0
        assert corpo["violacoes"] == []
        assert corpo["eventos"] == []
        assert corpo["total_eventos"] == 0
        assert corpo["ultimos"] == []

    def test_conta_violacoes_e_status(self, client, db_session):
        uid = _user_id(db_session)
        _call(
            db_session,
            uid,
            status="guardrail_blocked",
            guardrail="price_violation",
        )
        _call(
            db_session,
            uid,
            status="guardrail_blocked",
            guardrail="price_violation",
        )
        _call(db_session, uid, status="format_retry")
        _call(db_session, uid, status="prose_fallback")

        corpo = client.get("/api/v1/llmops/guardrails").json()

        assert corpo["bloqueios"] == 2
        assert corpo["retries_formato"] == 1
        assert corpo["fallback_prosa"] == 1
        assert corpo["violacoes"] == [{"kind": "price_violation", "eventos": 2}]

    def test_eventos_por_tipo_e_ultimos(self, client, db_session):
        uid = _user_id(db_session)
        for minutos in (30, 20, 10):
            _event(db_session, uid, "rate_limited", minutos_atras=minutos)
        _event(db_session, uid, "login_failed", minutos_atras=5)

        corpo = client.get("/api/v1/llmops/guardrails").json()

        assert corpo["total_eventos"] == 4
        por_tipo = {linha["kind"]: linha for linha in corpo["eventos"]}
        assert por_tipo["rate_limited"]["eventos"] == 3
        assert por_tipo["login_failed"]["eventos"] == 1
        assert por_tipo["rate_limited"]["ultimo"] is not None
        # Mais recentes primeiro e no máximo 10.
        assert len(corpo["ultimos"]) == 4
        assert corpo["ultimos"][0]["kind"] == "login_failed"

    def test_isolamento_entre_usuarios(self, client, make_user, db_session):
        make_user("outro@syslink.com")
        outro = _user_id(db_session, "outro@syslink.com")
        _event(db_session, outro, "rate_limited")
        _call(db_session, outro, status="guardrail_blocked", guardrail="price_violation")

        corpo = client.get("/api/v1/llmops/guardrails").json()

        assert corpo["total_eventos"] == 0
        assert corpo["bloqueios"] == 0


class TestEventosGravados:
    def test_rate_limit_registra_evento(self, client, db_session, monkeypatch):
        from app.config import settings
        from app.dependencies.rate_limit import limiter

        monkeypatch.setattr(settings, "rate_limit_user_per_minute", 1)
        limiter.reset()

        assert client.get("/api/v1/llmops/overview").status_code == 200
        assert client.get("/api/v1/llmops/overview").status_code == 429

        evento = (
            db_session.query(SecurityEvent)
            .filter(SecurityEvent.kind == "rate_limited")
            .one()
        )
        assert evento.user_id == _user_id(db_session)
        assert evento.route == "/api/v1/llmops/overview"
        # O IP nunca é gravado cru.
        assert evento.ip_hash and "unknown" not in evento.ip_hash

    def test_login_errado_registra_evento(self, unauth_client, db_session):
        res = unauth_client.post(
            "/api/v1/auth/login",
            json={"email": "naoexiste@syslink.com", "password": "senha12345"},
        )

        assert res.status_code == 401
        evento = (
            db_session.query(SecurityEvent)
            .filter(SecurityEvent.kind == "login_failed")
            .one()
        )
        # Conta inexistente: sem user_id e sem e-mail no detalhe.
        assert evento.user_id is None
        assert evento.detail == "unknown_email"

    def test_token_invalido_registra_evento(self, unauth_client, db_session):
        res = unauth_client.get(
            "/api/v1/llmops/overview",
            headers={"Authorization": "Bearer token-forjado"},
        )

        assert res.status_code == 401
        evento = (
            db_session.query(SecurityEvent)
            .filter(SecurityEvent.kind == "invalid_token")
            .one()
        )
        assert evento.detail == "decode_failed"

    def test_teto_de_gasto_registra_evento(self, db_session, monkeypatch):
        """Chamada barrada pelo teto também é evento de segurança."""
        from app.config import settings
        from app.services import llm_client

        uid = _user_id(db_session)
        # Gasto já no teto: a linha de custo é o que o guarda lê.
        _call(db_session, uid, cost_usd="5.00000000", created_at=utcnow())
        monkeypatch.setattr(settings, "llmops_daily_budget_usd", 1.0)

        cliente = llm_client.LLMClient(AiCallRepository(db_session, uid))
        with pytest.raises(llm_client.BudgetExceededError):
            asyncio.run(
                cliente.chat(
                    feature="copiloto",
                    messages=[{"role": "user", "content": "oi"}],
                )
            )

        evento = (
            db_session.query(SecurityEvent)
            .filter(SecurityEvent.kind == "budget_exceeded")
            .one()
        )
        assert evento.user_id == uid


class TestAlerts:
    def test_sem_metricas_nao_alerta(self, client):
        assert client.get("/api/v1/llmops/alerts").json()["alertas"] == []

    def test_taxa_de_erro_alta_vira_critico(self, client, db_session):
        uid = _user_id(db_session)
        for _ in range(3):
            _call(db_session, uid, status="error")
        for _ in range(7):
            _call(db_session, uid)

        alertas = client.get("/api/v1/llmops/alerts").json()["alertas"]

        assert [a["kind"] for a in alertas] == ["error_rate"]
        assert alertas[0]["severity"] == "critico"

    def test_amostra_pequena_nao_alerta(self, client, db_session):
        """1 erro em 3 chamadas é ruído, não incidente."""
        uid = _user_id(db_session)
        _call(db_session, uid, status="error")
        _call(db_session, uid)
        _call(db_session, uid)

        assert client.get("/api/v1/llmops/alerts").json()["alertas"] == []

    def test_guardrail_bloqueando_muito(self, client, db_session):
        uid = _user_id(db_session)
        for _ in range(3):
            _call(db_session, uid, status="guardrail_blocked", guardrail="price_violation")
        for _ in range(7):
            _call(db_session, uid)

        alertas = client.get("/api/v1/llmops/alerts").json()["alertas"]

        assert [a["kind"] for a in alertas] == ["guardrail_blocked"]
        assert alertas[0]["severity"] == "aviso"

    def test_teto_quase_no_fim(self, client, db_session, monkeypatch):
        from app.config import settings

        uid = _user_id(db_session)
        _call(db_session, uid, cost_usd="8.00000000", created_at=utcnow())
        monkeypatch.setattr(settings, "llmops_daily_budget_usd", 10.0)

        alertas = client.get("/api/v1/llmops/alerts").json()["alertas"]

        assert [a["kind"] for a in alertas] == ["budget_near_limit"]
        assert alertas[0]["severity"] == "aviso"

    def test_teto_estourado_vira_critico(self, client, db_session, monkeypatch):
        from app.config import settings

        uid = _user_id(db_session)
        _call(db_session, uid, cost_usd="12.00000000", created_at=utcnow())
        monkeypatch.setattr(settings, "llmops_daily_budget_usd", 10.0)

        alertas = client.get("/api/v1/llmops/alerts").json()["alertas"]

        assert alertas[0]["kind"] == "budget_exceeded"
        assert alertas[0]["severity"] == "critico"


class TestRetencao:
    def test_purga_apaga_apenas_o_que_venceu(self, db_session):
        uid = _user_id(db_session)
        antiga = _call(db_session, uid, minutos_atras=60 * 24 * 100)  # 100 dias
        recente = _call(db_session, uid)
        # Guarda os ids ANTES da purga: depois de apagada, tocar no objeto
        # expirado dispara refresh e o SQLAlchemy levanta ObjectDeletedError.
        antiga_id, recente_id = antiga.id, recente.id

        apagadas = AiCallRepository(db_session).purge_before(
            utcnow() - timedelta(days=90)
        )

        assert apagadas == 1
        # A sessão ainda tem o objeto antigo no identity map: expira antes
        # de reler, senão o acesso levantaria ObjectDeletedError.
        db_session.expire_all()
        restantes = {row.id for row in db_session.query(AiCall).all()}
        assert restantes == {recente_id}
        assert antiga_id not in restantes


class TestSecurityRepository:
    def test_falha_de_gravacao_nao_levanta(self):
        """Telemetria de segurança não pode derrubar a request defendida."""

        class SemBanco:
            def add(self, _row):
                raise RuntimeError("banco fora")

            def rollback(self):
                pass

        assert SecurityRepository(SemBanco()).record(kind="rate_limited") is None
