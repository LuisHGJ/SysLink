"""Testes do painel LLMOps (fase 1): /overview, /timeseries e /calls.

As linhas de `ai_calls` são inseridas direto no banco de teste, com
`created_at` controlado — é o único jeito de testar janela de tempo,
percentil e bucket sem depender do relógio da máquina.
"""
from datetime import timedelta

import pytest

from app.models.ai_call_model import AiCall
from app.models.user_model import User
from app.services.llmops_service import utcnow


def _user_id(db, email: str = "tester@syslink.com") -> int:
    return db.query(User).filter(User.email == email).one().id


def _call(db, user_id: int, *, minutos_atras: int = 5, feature="copiloto", **kwargs) -> AiCall:
    """Insere uma chamada com `created_at` no passado (minutos)."""
    campos = {
        "feature": feature,
        "provider": "openrouter",
        "model": "nvidia/nemotron-3.5-lightning:free",
        "status": "ok",
        "latency_ms": 800,
        "tokens_in": 100,
        "tokens_out": 40,
        "cost_usd": 0,
        "created_at": utcnow() - timedelta(minutes=minutos_atras),
    }
    campos.update(kwargs)
    row = AiCall(user_id=user_id, **campos)
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


class TestAuth:
    def test_overview_requires_auth(self, unauth_client):
        assert unauth_client.get("/api/v1/llmops/overview").status_code == 401

    def test_calls_requires_auth(self, unauth_client):
        assert unauth_client.get("/api/v1/llmops/calls").status_code == 401


class TestOverview:
    def test_periodo_vazio_devolve_zeros(self, client):
        """Base nova: a tela precisa desenhar 0, e não quebrar."""
        res = client.get("/api/v1/llmops/overview")

        assert res.status_code == 200
        corpo = res.json()
        assert corpo["chamadas"] == 0
        assert corpo["taxa_erro"] == 0.0
        assert corpo["latencia_p95"] == 0
        assert corpo["custo_usd"] == 0.0
        assert corpo["por_feature"] == []
        assert corpo["por_modelo"] == []

    def test_resume_chamadas_custo_e_erro(self, client, db_session):
        uid = _user_id(db_session)
        _call(db_session, uid, latency_ms=100)
        _call(db_session, uid, latency_ms=200, cost_usd="0.00150000")
        _call(db_session, uid, status="error", latency_ms=5000)
        _call(db_session, uid, feature="classificacao", status="guardrail_blocked")

        res = client.get("/api/v1/llmops/overview?range=24h")

        assert res.status_code == 200
        corpo = res.json()
        assert corpo["chamadas"] == 4
        assert corpo["erros"] == 1
        assert corpo["taxa_erro"] == pytest.approx(0.25)
        assert corpo["custo_usd"] == pytest.approx(0.0015)
        assert corpo["bloqueios_guardrail"] == 1
        assert corpo["tokens_in"] == 400
        assert corpo["tokens_out"] == 160
        # p95 de [100, 200, 5000, 800] ≈ 4100 (interpolação linear).
        assert 3800 <= corpo["latencia_p95"] <= 4400
        assert corpo["latencia_p50"] >= 200

        features = {item["feature"]: item for item in corpo["por_feature"]}
        assert features["copiloto"]["chamadas"] == 3
        assert features["copiloto"]["erros"] == 1
        assert features["classificacao"]["chamadas"] == 1

    def test_fora_da_janela_nao_conta(self, client, db_session):
        uid = _user_id(db_session)
        _call(db_session, uid, minutos_atras=60 * 30)  # 30h atrás

        assert client.get("/api/v1/llmops/overview?range=24h").json()["chamadas"] == 0
        assert client.get("/api/v1/llmops/overview?range=7d").json()["chamadas"] == 1

    def test_isolamento_entre_usuarios(self, client, make_user, db_session):
        """Chamada de outro usuário não pode aparecer no meu painel."""
        make_user("outro@syslink.com")
        outro_id = _user_id(db_session, "outro@syslink.com")
        _call(db_session, outro_id, latency_ms=999)
        _call(db_session, _user_id(db_session), latency_ms=100)

        corpo = client.get("/api/v1/llmops/overview").json()

        assert corpo["chamadas"] == 1
        assert corpo["latencia_p95"] == 100

    def test_range_invalido_vira_422(self, client):
        assert client.get("/api/v1/llmops/overview?range=1y").status_code == 422


class TestTimeseries:
    def test_buckets_vazios_aparecem_zerados(self, client):
        res = client.get("/api/v1/llmops/timeseries?range=24h&bucket=hour")

        assert res.status_code == 200
        serie = res.json()
        assert len(serie) >= 24
        assert all(ponto["chamadas"] == 0 for ponto in serie)

    def test_agrupa_por_hora(self, client, db_session):
        uid = _user_id(db_session)
        # Duas chamadas na MESMA hora: "10 e 20 min atrás" cruzava a virada
        # da hora dependendo do minuto em que o teste rodasse.
        inicio_da_hora = utcnow().replace(minute=0, second=0, microsecond=0)
        atras = int((utcnow() - inicio_da_hora).total_seconds() // 60)
        _call(db_session, uid, minutos_atras=atras, cost_usd="0.00020000")
        _call(db_session, uid, minutos_atras=max(atras - 1, 0))

        serie = client.get("/api/v1/llmops/timeseries?range=24h&bucket=hour").json()
        com_chamada = [ponto for ponto in serie if ponto["chamadas"] > 0]

        assert len(com_chamada) == 1
        assert com_chamada[0]["chamadas"] == 2
        assert com_chamada[0]["custo_usd"] == pytest.approx(0.0002)
        assert com_chamada[0]["bucket"].endswith(":00")

    def test_agrupa_por_dia(self, client, db_session):
        uid = _user_id(db_session)
        _call(db_session, uid, minutos_atras=60 * 26)  # ontem
        _call(db_session, uid, minutos_atras=10)

        serie = client.get("/api/v1/llmops/timeseries?range=7d&bucket=day").json()

        assert len(serie) >= 7
        assert sum(ponto["chamadas"] for ponto in serie) == 2


class TestCalls:
    def test_lista_mais_recente_primeiro(self, client, db_session):
        uid = _user_id(db_session)
        _call(db_session, uid, minutos_atras=30, feature="copiloto")
        _call(db_session, uid, minutos_atras=5, feature="classificacao")

        corpo = client.get("/api/v1/llmops/calls").json()

        assert corpo["total"] == 2
        assert corpo["page"] == 1
        assert corpo["itens"][0]["feature"] == "classificacao"
        # Campos que a tabela usa
        item = corpo["itens"][0]
        for campo in ("id", "created_at", "status", "latency_ms", "custo_usd"):
            assert campo in item

    def test_filtro_por_feature_e_status(self, client, db_session):
        uid = _user_id(db_session)
        _call(db_session, uid, feature="copiloto")
        _call(db_session, uid, feature="classificacao", status="error")

        por_feature = client.get("/api/v1/llmops/calls?feature=classificacao").json()
        por_status = client.get("/api/v1/llmops/calls?status=error").json()

        assert por_feature["total"] == 1
        assert por_feature["itens"][0]["feature"] == "classificacao"
        assert por_status["total"] == 1
        assert por_status["itens"][0]["status"] == "error"

    def test_paginacao(self, client, db_session):
        uid = _user_id(db_session)
        for _ in range(3):
            _call(db_session, uid)

        primeira = client.get("/api/v1/llmops/calls?page=1&page_size=2").json()
        segunda = client.get("/api/v1/llmops/calls?page=2&page_size=2").json()

        assert primeira["total"] == 3
        assert len(primeira["itens"]) == 2
        assert len(segunda["itens"]) == 1
        assert primeira["itens"][0]["id"] != segunda["itens"][0]["id"]

    def test_nao_expoe_preview_de_outro_usuario(self, client, make_user, db_session):
        make_user("outro@syslink.com")
        outro_id = _user_id(db_session, "outro@syslink.com")
        _call(db_session, outro_id)

        assert client.get("/api/v1/llmops/calls").json()["total"] == 0

    def test_page_size_acima_do_teto_vira_422(self, client):
        assert client.get("/api/v1/llmops/calls?page_size=999").status_code == 422
