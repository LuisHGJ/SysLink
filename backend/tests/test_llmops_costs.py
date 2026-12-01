"""Testes da fase 2 do LLMOps: custo de Apify/Tavily e teto diário em US$.

Dois focos:
- o gasto das ferramentas não-LLM precisa ser gravado na fonte certa
  (`external_costs`) com unidade auditável (resultado x crédito);
- o teto diário corta a chamada ANTES de gastar (429), somando LLM e
  ferramentas na mesma moeda.
"""
import json
from datetime import timedelta

import pytest

from app.config import settings
from app.models.ai_call_model import AiCall
from app.models.external_cost_model import ExternalCost
from app.models.user_model import User
from app.repositories.cost_repository import CostRepository
from app.services.excavator_service import ExcavatorService
from app.services.llm_client import LLMClient
from app.services.llmops_service import utcnow
from app.services.tool_pricing import apify_cost, tavily_cost


def _user_id(db, email: str = "tester@syslink.com") -> int:
    return db.query(User).filter(User.email == email).one().id


def _perfil(indice: int) -> dict:
    return {
        "username": f"perfil{indice}",
        "fullName": f"Perfil {indice}",
        "biography": f"bio {indice}",
        "followersCount": 100,
    }


def _external(db, user_id: int, *, provider="apify", units=100, unit_kind="result",
              custo="0.27", minutos_atras=5) -> ExternalCost:
    row = ExternalCost(
        user_id=user_id,
        provider=provider,
        units=units,
        unit_kind=unit_kind,
        cost_usd=custo,
        created_at=utcnow() - timedelta(minutes=minutos_atras),
    )
    db.add(row)
    db.commit()
    return row


def _ai_call(db, user_id: int, *, custo="0.002", minutos_atras=5, **kwargs) -> AiCall:
    campos = {
        "feature": "copiloto",
        "provider": "openrouter",
        "model": "openai/gpt-4o-mini",
        "status": "ok",
        "latency_ms": 500,
        "tokens_in": 100,
        "tokens_out": 50,
        "cost_usd": custo,
        "created_at": utcnow() - timedelta(minutes=minutos_atras),
    }
    campos.update(kwargs)
    row = AiCall(user_id=user_id, **campos)
    db.add(row)
    db.commit()
    return row


# ── Dublê do provedor de chat (só para exercitar o guarda de orçamento) ──
class _Resposta:
    def __init__(self, corpo, status=200):
        self._corpo = corpo
        self.status_code = status
        self.text = json.dumps(corpo)

    def json(self):
        return self._corpo


class _HttpFalso:
    async def post(self, url, headers=None, json=None, timeout=None):
        return _Resposta(
            {
                "choices": [
                    {
                        "message": {
                            "content": '{"raciocinio": "etapa", "mensagem": "Oi!"}'
                        }
                    }
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5},
            }
        )


@pytest.fixture()
def chat_falso(monkeypatch):
    monkeypatch.setattr(LLMClient, "_http", lambda self: _HttpFalso())
    monkeypatch.setattr(settings, "openrouter_api_key", "test-key")


def _reply(client):
    return client.post(
        "/api/v1/messages/reply",
        json={"mensagens": [{"autor": "cliente", "texto": "oi, tudo bem?"}]},
    )


# ── Custo das fontes de scraping ──────────────────────────────────
class TestCustoDasFerramentas:
    async def test_apify_cobra_por_resultado_e_tavily_por_busca(
        self, client, db_session, monkeypatch
    ):
        monkeypatch.setattr(settings, "apify_api_token", "apify-test")
        monkeypatch.setattr(settings, "tavily_api_key", "tvly-test")

        async def fake_classify(self, niche, profiles):
            return [None] * len(profiles)

        monkeypatch.setattr(ExcavatorService, "_ai_classify", fake_classify)
        monkeypatch.setattr(
            ExcavatorService,
            "_apify_search",
            lambda self, niche, count: [_perfil(i) for i in range(3)],
        )

        async def fake_tavily(self, niche, count):
            return [_perfil(10), _perfil(11)]

        monkeypatch.setattr(ExcavatorService, "_tavily_search", fake_tavily)

        service = ExcavatorService(
            None, CostRepository(db_session, _user_id(db_session))
        )
        leads = await service.excavate("cafeterias", 10)

        assert len(leads) == 5
        rows = {row.provider: row for row in db_session.query(ExternalCost).all()}
        # 3 perfis entregues pela Apify → 3 resultados cobrados.
        assert rows["apify"].units == 3
        assert rows["apify"].unit_kind == "result"
        assert float(rows["apify"].cost_usd) == float(apify_cost(3))
        # Tavily cobra 1 crédito pela busca, não pelo número de resultados.
        assert rows["tavily"].units == 1
        assert rows["tavily"].unit_kind == "credit"
        assert float(rows["tavily"].cost_usd) == float(tavily_cost())
        # Custo e IA ficam ligados ao mesmo lote da escavação.
        assert rows["apify"].batch_id == service.batch_id
        assert rows["apify"].user_id == _user_id(db_session)

    async def test_fonte_que_falhou_nao_inventa_consumo(
        self, client, db_session, monkeypatch
    ):
        monkeypatch.setattr(settings, "apify_api_token", "apify-test")
        monkeypatch.setattr(settings, "tavily_api_key", "tvly-test")

        async def fake_classify(self, niche, profiles):
            return [None] * len(profiles)

        def apify_falha(self, niche, count):
            raise ValueError("boom")

        async def fake_tavily(self, niche, count):
            return [_perfil(1)]

        monkeypatch.setattr(ExcavatorService, "_ai_classify", fake_classify)
        monkeypatch.setattr(ExcavatorService, "_apify_search", apify_falha)
        monkeypatch.setattr(ExcavatorService, "_tavily_search", fake_tavily)

        service = ExcavatorService(
            None, CostRepository(db_session, _user_id(db_session))
        )
        await service.excavate("padarias", 5)

        provedores = [row.provider for row in db_session.query(ExternalCost).all()]
        assert provedores == ["tavily"]

    async def test_sem_recorder_a_busca_continua(self, client, db_session, monkeypatch):
        """Sem repository de custo (testes, uso avulso) nada pode quebrar."""
        monkeypatch.setattr(settings, "apify_api_token", "apify-test")

        async def fake_classify(self, niche, profiles):
            return [None] * len(profiles)

        monkeypatch.setattr(ExcavatorService, "_ai_classify", fake_classify)
        monkeypatch.setattr(
            ExcavatorService, "_apify_search", lambda self, niche, count: [_perfil(1)]
        )

        leads = await ExcavatorService().excavate("livrarias", 1)

        assert len(leads) == 1
        assert db_session.query(ExternalCost).count() == 0


# ── Aba de Custos ─────────────────────────────────────────────────
class TestEndpointDeCustos:
    def test_soma_llm_e_ferramentas(self, client, db_session):
        uid = _user_id(db_session)
        _ai_call(db_session, uid, custo="0.002", tokens_in=100, tokens_out=50)
        _external(db_session, uid, provider="apify", units=100, custo="0.27")

        corpo = client.get("/api/v1/llmops/costs?range=24h").json()

        assert corpo["llm_usd"] == pytest.approx(0.002)
        assert corpo["ferramentas_usd"] == pytest.approx(0.27)
        assert corpo["total_usd"] == pytest.approx(0.272)
        linhas = {linha["provider"]: linha for linha in corpo["linhas"]}
        assert linhas["openrouter"]["model"] == "openai/gpt-4o-mini"
        assert linhas["openrouter"]["unidades"] == 150  # tokens
        assert linhas["apify"]["model"] is None
        assert linhas["apify"]["unidades"] == 100  # resultados

    def test_periodo_vazio_devolve_zeros(self, client):
        corpo = client.get("/api/v1/llmops/costs").json()

        assert corpo["total_usd"] == 0.0
        assert corpo["linhas"] == []
        assert corpo["orcamento"]["ativo"] is False

    def test_fora_da_janela_nao_conta(self, client, db_session):
        uid = _user_id(db_session)
        _external(db_session, uid, custo="9.99", minutos_atras=60 * 30)

        assert client.get("/api/v1/llmops/costs?range=24h").json()["total_usd"] == 0.0
        assert client.get("/api/v1/llmops/costs?range=7d").json()["total_usd"] > 0

    def test_isolamento_entre_usuarios(self, client, make_user, db_session):
        make_user("outro@syslink.com")
        _external(db_session, _user_id(db_session, "outro@syslink.com"), custo="5.00")

        assert client.get("/api/v1/llmops/costs").json()["total_usd"] == 0.0

    def test_mostra_o_teto_quando_configurado(self, client, db_session, monkeypatch):
        monkeypatch.setattr(settings, "llmops_daily_budget_usd", 5.0)
        uid = _user_id(db_session)
        _ai_call(db_session, uid, custo="0.5")
        _external(db_session, uid, custo="1.25")

        orcamento = client.get("/api/v1/llmops/costs").json()["orcamento"]

        assert orcamento["ativo"] is True
        assert orcamento["limite_usd"] == pytest.approx(5.0)
        assert orcamento["gasto_hoje_usd"] == pytest.approx(1.75)
        assert orcamento["restante_usd"] == pytest.approx(3.25)
        assert orcamento["renova_em"]


# ── Teto diário ───────────────────────────────────────────────────
class TestTetoDiario:
    def test_estourou_o_teto_vira_429_antes_de_gastar(
        self, client, db_session, chat_falso, monkeypatch
    ):
        monkeypatch.setattr(settings, "llmops_daily_budget_usd", 0.01)
        _ai_call(db_session, _user_id(db_session), custo="0.02")

        res = _reply(client)

        assert res.status_code == 429
        assert res.headers["Retry-After"]
        assert "Teto diário" in res.json()["detail"]
        # A tentativa barrada também vira telemetria (sem custo).
        ultima = db_session.query(AiCall).order_by(AiCall.id.desc()).first()
        assert ultima.error_code == "budget_exceeded"
        assert float(ultima.cost_usd) == 0.0

    def test_gasto_com_ferramenta_conta_no_teto(
        self, client, db_session, chat_falso, monkeypatch
    ):
        monkeypatch.setattr(settings, "llmops_daily_budget_usd", 0.01)
        _external(db_session, _user_id(db_session), custo="0.02")

        assert _reply(client).status_code == 429

    def test_gasto_de_ontem_nao_conta(self, client, db_session, chat_falso, monkeypatch):
        monkeypatch.setattr(settings, "llmops_daily_budget_usd", 0.01)
        _ai_call(
            db_session, _user_id(db_session), custo="5.00", minutos_atras=60 * 30
        )

        assert _reply(client).status_code == 200

    def test_teto_desligado_nao_bloqueia(self, client, db_session, chat_falso, monkeypatch):
        monkeypatch.setattr(settings, "llmops_daily_budget_usd", 0)
        _ai_call(db_session, _user_id(db_session), custo="99.00")

        assert _reply(client).status_code == 200

    def test_gasto_de_outro_usuario_nao_consome_meu_teto(
        self, client, make_user, db_session, chat_falso, monkeypatch
    ):
        monkeypatch.setattr(settings, "llmops_daily_budget_usd", 0.01)
        make_user("outro@syslink.com")
        _ai_call(db_session, _user_id(db_session, "outro@syslink.com"), custo="5.00")

        assert _reply(client).status_code == 200
