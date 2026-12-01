"""Testes da fase 3 do LLMOps: feedback humano (👍/👎) e aba Qualidade.

O ponto central é que o voto fica ligado a UMA chamada (`ai_calls.id`) e é
idempotente por usuário: clicar duas vezes troca o voto em vez de inflar a
taxa de aprovação.
"""
import json
from datetime import timedelta

import pytest

from app.config import settings
from app.models.ai_call_model import AiCall
from app.models.ai_feedback_model import AiFeedback
from app.models.user_model import User
from app.services.llm_client import LLMClient
from app.services.llmops_service import utcnow


def _user_id(db, email: str = "tester@syslink.com") -> int:
    return db.query(User).filter(User.email == email).one().id


def _call(
    db, user_id: int, *, prompt_version: str | None = "abc123", minutos_atras: int = 5
) -> AiCall:
    row = AiCall(
        user_id=user_id,
        feature="copiloto",
        provider="openrouter",
        model="nvidia/nemotron-3.5-lightning:free",
        prompt_version=prompt_version,
        status="ok",
        latency_ms=800,
        tokens_in=100,
        tokens_out=40,
        cost_usd=0,
        created_at=utcnow() - timedelta(minutes=minutos_atras),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _vote(db, user_id: int, call_id: int, rating: str, **kwargs) -> AiFeedback:
    row = AiFeedback(
        user_id=user_id,
        ai_call_id=call_id,
        feature="copiloto",
        rating=rating,
        prompt_version=kwargs.get("prompt_version", "abc123"),
        reason=kwargs.get("reason"),
        created_at=utcnow() - timedelta(minutes=kwargs.get("minutos_atras", 5)),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


# ── Dublê do provedor de chat (para gerar uma chamada de verdade) ────
class _Resposta:
    def __init__(self, corpo):
        self._corpo = corpo
        self.status_code = 200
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
                            "content": (
                                '{"raciocinio": "etapa 2", '
                                '"mensagem": "O que vocês vendem hoje?"}'
                            )
                        }
                    }
                ],
                "usage": {"prompt_tokens": 20, "completion_tokens": 8},
            }
        )


@pytest.fixture()
def ia_falsa(monkeypatch):
    """Provedor falso: a chamada é registrada em `ai_calls` de verdade."""
    monkeypatch.setattr(LLMClient, "_http", lambda self: _HttpFalso())
    monkeypatch.setattr(settings, "openrouter_api_key", "test-key")


def _make_lead(client) -> int:
    res = client.post(
        "/api/v1/leads",
        json={
            "nome": "Academia Iron",
            "empresa": "Iron Fitness",
            "instagram": "@ironfitness",
            "produto": "Sistema",
            "dificuldade": "Médio",
        },
    )
    assert res.status_code == 201, res.json()
    return res.json()["id"]


class TestAuth:
    def test_feedback_requires_auth(self, unauth_client):
        res = unauth_client.post(
            "/api/v1/llmops/feedback", json={"ai_call_id": 1, "rating": "up"}
        )
        assert res.status_code == 401

    def test_quality_requires_auth(self, unauth_client):
        assert unauth_client.get("/api/v1/llmops/quality").status_code == 401


class TestVoto:
    def test_grava_voto_ligado_a_chamada(self, client, db_session):
        chamada = _call(db_session, _user_id(db_session))

        res = client.post(
            "/api/v1/llmops/feedback",
            json={"ai_call_id": chamada.id, "rating": "down", "reason": "citou preço errado"},
        )

        assert res.status_code == 201
        corpo = res.json()
        assert corpo["ai_call_id"] == chamada.id
        assert corpo["rating"] == "down"
        row = db_session.query(AiFeedback).one()
        # A versão do prompt é copiada da chamada: é o que permite ligar
        # queda de qualidade à mudança do prompt.
        assert row.prompt_version == chamada.prompt_version
        assert row.user_id == chamada.user_id

    def test_segundo_voto_troca_em_vez_de_duplicar(self, client, db_session):
        chamada = _call(db_session, _user_id(db_session))

        client.post(
            "/api/v1/llmops/feedback",
            json={"ai_call_id": chamada.id, "rating": "down"},
        )
        res = client.post(
            "/api/v1/llmops/feedback",
            json={"ai_call_id": chamada.id, "rating": "up"},
        )

        assert res.status_code == 201
        assert db_session.query(AiFeedback).count() == 1
        assert db_session.query(AiFeedback).one().rating == "up"
        # Um voto → um avaliado (a taxa não infla com clique repetido).
        assert client.get("/api/v1/llmops/quality").json()["avaliados"] == 1

    def test_chamada_de_outro_usuario_nao_pode_ser_avaliada(
        self, client, make_user, db_session
    ):
        make_user("outro@syslink.com")
        alheia = _call(db_session, _user_id(db_session, "outro@syslink.com"))

        res = client.post(
            "/api/v1/llmops/feedback",
            json={"ai_call_id": alheia.id, "rating": "up"},
        )

        assert res.status_code == 404
        assert db_session.query(AiFeedback).count() == 0

    def test_chamada_inexistente_vira_404(self, client):
        res = client.post(
            "/api/v1/llmops/feedback", json={"ai_call_id": 999, "rating": "up"}
        )
        assert res.status_code == 404

    def test_rating_invalido_vira_422(self, client, db_session):
        chamada = _call(db_session, _user_id(db_session))
        res = client.post(
            "/api/v1/llmops/feedback",
            json={"ai_call_id": chamada.id, "rating": "meh"},
        )
        assert res.status_code == 422


class TestCoerenciaAoRecarregar:
    """O voto não pode sumir quando a conversa é reaberta."""

    def test_sugestao_recarregada_mantem_call_id_e_voto(
        self, client, db_session, ia_falsa
    ):
        lead_id = _make_lead(client)
        res = client.post(
            "/api/v1/messages/reply",
            json={
                "mensagens": [{"autor": "cliente", "texto": "oi, tudo bem?"}],
                "lead_id": lead_id,
            },
        )
        assert res.status_code == 200, res.json()
        call_id = res.json()["call_id"]
        assert call_id is not None

        client.post(
            "/api/v1/llmops/feedback",
            json={"ai_call_id": call_id, "rating": "up"},
        )

        historico = client.get(f"/api/v1/messages/lead/{lead_id}").json()
        sugestao = [m for m in historico if m["autor"] == "vendedor"][0]

        # Sem isso, o 👍/👎 desaparecia (e o voto sumia) ao reabrir.
        assert sugestao["call_id"] == call_id
        assert sugestao["rating"] == "up"

    def test_abertura_por_script_nao_tem_call_id(self, client):
        """A abertura é script local, não IA: nada de avaliar o que não é modelo."""
        lead_id = _make_lead(client)
        client.post(
            "/api/v1/messages",
            json={"autor": "vendedor", "texto": "Oi! Tudo bem?", "lead_id": lead_id},
        )

        historico = client.get(f"/api/v1/messages/lead/{lead_id}").json()

        assert historico[-1]["call_id"] is None
        assert historico[-1]["rating"] is None

    def test_voto_de_outro_usuario_nao_aparece_no_meu_historico(
        self, client, make_user, db_session
    ):
        make_user("outro@syslink.com")
        outro = _user_id(db_session, "outro@syslink.com")
        alheia = _call(db_session, outro)
        _vote(db_session, outro, alheia.id, "down")

        lead_id = _make_lead(client)
        client.post(
            "/api/v1/messages",
            json={
                "autor": "vendedor",
                "texto": "sugestão antiga",
                "lead_id": lead_id,
                "call_id": alheia.id,
            },
        )

        historico = client.get(f"/api/v1/messages/lead/{lead_id}").json()

        # O voto do outro usuário existe, mas não é meu: não vaza na minha tela.
        assert historico[-1]["call_id"] == alheia.id
        assert historico[-1]["rating"] is None


class TestAbaQualidade:
    def test_sem_feedback_devolve_zeros(self, client):
        corpo = client.get("/api/v1/llmops/quality").json()

        assert corpo["avaliados"] == 0
        assert corpo["taxa_aprovacao"] == 0.0
        assert corpo["por_prompt_version"] == []
        assert corpo["ultimos_negativos"] == []

    def test_taxa_de_aprovacao(self, client, db_session):
        uid = _user_id(db_session)
        c1, c2, c3 = (_call(db_session, uid) for _ in range(3))
        _vote(db_session, uid, c1.id, "up")
        _vote(db_session, uid, c2.id, "up")
        _vote(db_session, uid, c3.id, "down", reason="genérico demais")

        corpo = client.get("/api/v1/llmops/quality").json()

        assert corpo["avaliados"] == 3
        assert corpo["positivos"] == 2
        assert corpo["negativos"] == 1
        assert corpo["taxa_aprovacao"] == pytest.approx(2 / 3)
        assert corpo["ultimos_negativos"][0]["reason"] == "genérico demais"

    def test_agrupa_por_versao_do_prompt(self, client, db_session):
        uid = _user_id(db_session)
        antiga = _call(db_session, uid, prompt_version="v1")
        nova_a = _call(db_session, uid, prompt_version="v2")
        nova_b = _call(db_session, uid, prompt_version="v2")
        _vote(db_session, uid, antiga.id, "up", prompt_version="v1")
        _vote(db_session, uid, nova_a.id, "down", prompt_version="v2")
        _vote(db_session, uid, nova_b.id, "down", prompt_version="v2")

        linhas = {
            linha["prompt_version"]: linha
            for linha in client.get("/api/v1/llmops/quality").json()[
                "por_prompt_version"
            ]
        }

        assert linhas["v1"]["taxa_aprovacao"] == 1.0
        assert linhas["v2"]["avaliados"] == 2
        assert linhas["v2"]["taxa_aprovacao"] == 0.0

    def test_so_mostra_votos_do_proprio_usuario(self, client, make_user, db_session):
        make_user("outro@syslink.com")
        outro = _user_id(db_session, "outro@syslink.com")
        _vote(db_session, outro, _call(db_session, outro).id, "down")

        corpo = client.get("/api/v1/llmops/quality").json()

        assert corpo["avaliados"] == 0

    def test_fora_da_janela_nao_conta(self, client, db_session):
        uid = _user_id(db_session)
        _vote(
            db_session,
            uid,
            _call(db_session, uid, minutos_atras=60 * 30).id,
            "down",
            minutos_atras=60 * 30,
        )

        assert client.get("/api/v1/llmops/quality?range=24h").json()["avaliados"] == 0
        assert client.get("/api/v1/llmops/quality?range=7d").json()["avaliados"] == 1

    def test_ultimos_negativos_limitado_a_cinco(self, client, db_session):
        uid = _user_id(db_session)
        for _ in range(7):
            _vote(db_session, uid, _call(db_session, uid).id, "down")

        assert len(client.get("/api/v1/llmops/quality").json()["ultimos_negativos"]) == 5
