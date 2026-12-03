"""Testes do assistente conversacional (loop, histórico e escrita).

Nenhum teste usa rede: `AssistantService._chat` é substituído por uma fila
de `LLMResult`, exatamente como `test_messages` faz com `MessageService`.
"""
import pytest

from app.config import settings
from app.exceptions import ExternalServiceError
from app.services.assistant_service import AssistantService
from app.services.llm_client import LLMResult


def _fala(texto: str) -> LLMResult:
    return LLMResult(content=texto)


def _tool(nome: str, argumentos: dict, call_id: str = "call_1") -> LLMResult:
    return LLMResult(
        content="",
        tool_calls=[
            {
                "id": call_id,
                "name": nome,
                "arguments": argumentos,
                "raw": __import__("json").dumps(argumentos),
            }
        ],
        finish_reason="tool_calls",
    )


@pytest.fixture()
def fake_chat(monkeypatch):
    """Instala uma fila de respostas e captura as mensagens enviadas."""

    def _install(*respostas: LLMResult):
        fila = list(respostas)
        estado = {"chamadas": 0, "mensagens": []}

        async def _chat(self, mensagens):
            estado["mensagens"].append(mensagens)
            estado["chamadas"] += 1
            return fila[min(estado["chamadas"] - 1, len(fila) - 1)]

        monkeypatch.setattr(AssistantService, "_chat", _chat)
        return estado

    return _install


def _lead(client, nome="Iron Fitness", produto="Link Tree", status="Negociando", **extra):
    res = client.post(
        "/api/v1/leads",
        json={
            "nome": nome,
            "produto": produto,
            "dificuldade": "Fácil",
            "status": status,
            **extra,
        },
    )
    assert res.status_code == 201, res.text
    return res.json()


def _pergunta(client, texto="quais leads de Link Tree não fecharam?", **extra):
    return client.post(
        "/api/v1/assistant/chat",
        json={"mensagens": [{"role": "user", "content": texto}], **extra},
    )


class TestValidation:
    def test_requires_auth(self, unauth_client):
        res = unauth_client.post(
            "/api/v1/assistant/chat",
            json={"mensagens": [{"role": "user", "content": "oi"}]},
        )
        assert res.status_code == 401

    def test_rejects_extra_field(self, client):
        res = client.post(
            "/api/v1/assistant/chat",
            json={
                "mensagens": [{"role": "user", "content": "oi"}],
                "foo": True,
            },
        )
        assert res.status_code == 422

    def test_last_message_must_be_user(self, client):
        res = client.post(
            "/api/v1/assistant/chat",
            json={
                "mensagens": [
                    {"role": "user", "content": "oi"},
                    {"role": "assistant", "content": "olá"},
                ]
            },
        )
        assert res.status_code == 422

    def test_unknown_lead_returns_404(self, client):
        res = _pergunta(client, lead_id=999)
        assert res.status_code == 404

    def test_without_api_key_returns_502(self, client, monkeypatch):
        monkeypatch.setattr(settings, "ai_assistant_api_key", "")
        # Sem a própria, a chave cai na da OpenRouter: derruba as duas.
        monkeypatch.setattr(settings, "openrouter_api_key", "")
        res = _pergunta(client)
        assert res.status_code == 502
        assert "OPENROUTER_API_KEY" in res.json()["detail"]


class TestToolLoop:
    def test_simple_answer_without_tools(self, client, fake_chat):
        estado = fake_chat(_fala("Você não tem leads de Link Tree fechados."))
        res = _pergunta(client)
        assert res.status_code == 200
        body = res.json()
        assert body["resposta"].startswith("Você não tem")
        assert body["ferramentas"] == []
        assert body["thread_id"] > 0
        assert estado["chamadas"] == 1

    def test_executes_tool_and_answers(self, client, fake_chat):
        _lead(client, nome="Iron Fitness")
        estado = fake_chat(
            _tool("buscar_leads", {"produto": "Link Tree"}),
            _fala("Você tem 1 lead de Link Tree: Iron Fitness."),
        )
        res = _pergunta(client)
        assert res.status_code == 200
        body = res.json()
        assert body["ferramentas"][0]["nome"] == "buscar_leads"
        assert body["ferramentas"][0]["ok"] is True
        assert body["citacoes"][0]["nome"] == "Iron Fitness"
        # A segunda chamada leva o resultado da ferramenta no histórico.
        papeis = [m["role"] for m in estado["mensagens"][1]]
        assert "tool" in papeis
        assert papeis.index("assistant") < papeis.index("tool")

    def test_tool_error_is_shown_to_model(self, client, fake_chat):
        fake_chat(
            _tool("buscar_leads", {"status": "Inexistente"}),
            _fala("Não encontrei com esse status."),
        )
        res = _pergunta(client)
        assert res.status_code == 200
        body = res.json()
        assert body["ferramentas"][0]["ok"] is False
        assert body["resposta"].startswith("Não encontrei")

    def test_max_rounds_is_bounded(self, client, fake_chat, monkeypatch):
        monkeypatch.setattr(settings, "ai_assistant_max_rounds", 2)
        estado = fake_chat(_tool("buscar_leads", {}, "call_x"))
        res = _pergunta(client)
        assert res.status_code == 200
        assert "Não consegui concluir" in res.json()["resposta"]
        assert estado["chamadas"] == 2


class TestHistory:
    def test_persists_turn_and_continues_thread(self, client, fake_chat):
        fake_chat(_fala("Primeira resposta."))
        primeira = _pergunta(client, "como está o funil?").json()
        thread_id = primeira["thread_id"]

        fake_chat(_fala("Segunda resposta."))
        segunda = _pergunta(client, "e os leads de Sistema?", thread_id=thread_id)
        assert segunda.status_code == 200
        assert segunda.json()["thread_id"] == thread_id

        thread = client.get(f"/api/v1/assistant/threads/{thread_id}").json()
        assert [m["role"] for m in thread] == [
            "user",
            "assistant",
            "user",
            "assistant",
        ]

        lista = client.get("/api/v1/assistant/threads").json()
        assert len(lista) == 1
        assert lista[0]["id"] == thread_id
        assert lista[0]["total"] == 4

    def test_thread_is_isolated_between_users(self, client, fake_chat, make_user):
        fake_chat(_fala("resposta"))
        thread_id = _pergunta(client).json()["thread_id"]
        outro = make_user("outro@syslink.com")

        assert client.get(
            f"/api/v1/assistant/threads/{thread_id}", headers=outro
        ).status_code == 404
        res = client.post(
            "/api/v1/assistant/chat",
            headers=outro,
            json={
                "mensagens": [{"role": "user", "content": "oi"}],
                "thread_id": thread_id,
            },
        )
        assert res.status_code == 404

    def test_delete_thread(self, client, fake_chat):
        fake_chat(_fala("resposta"))
        thread_id = _pergunta(client).json()["thread_id"]
        assert client.delete(f"/api/v1/assistant/threads/{thread_id}").status_code == 204
        assert client.get(f"/api/v1/assistant/threads/{thread_id}").status_code == 404


class TestFailureLeavesNoEmptyThread:
    """Falha de IA não pode criar/alterar conversa — nem deixar thread vazia."""

    def test_502_sem_chave_nao_cria_conversa(self, client, monkeypatch):
        monkeypatch.setattr(settings, "ai_assistant_api_key", "")
        # Sem a própria, a chave cai na da OpenRouter: derruba as duas.
        monkeypatch.setattr(settings, "openrouter_api_key", "")
        res = _pergunta(client)
        assert res.status_code == 502
        assert client.get("/api/v1/assistant/threads").json() == []

    def test_falha_no_loop_nao_cria_conversa(self, client, monkeypatch):
        async def _boom(self, mensagens):
            raise ExternalServiceError("Provedor indisponível.")

        monkeypatch.setattr(AssistantService, "_chat", _boom)
        res = _pergunta(client)
        assert res.status_code == 502
        assert client.get("/api/v1/assistant/threads").json() == []

    def test_falha_em_thread_existente_preserva_historico(self, client, fake_chat, monkeypatch):
        fake_chat(_fala("Primeira resposta."))
        thread_id = _pergunta(client).json()["thread_id"]

        async def _boom(self, mensagens):
            raise ExternalServiceError("Provedor indisponível.")

        monkeypatch.setattr(AssistantService, "_chat", _boom)
        res = _pergunta(client, "e agora?", thread_id=thread_id)
        assert res.status_code == 502

        thread = client.get(f"/api/v1/assistant/threads/{thread_id}").json()
        assert [m["role"] for m in thread] == ["user", "assistant"]
        lista = client.get("/api/v1/assistant/threads").json()
        assert len(lista) == 1


class TestFeedback:
    def test_rating_reidrata_no_historico(self, client, db_session, fake_chat):
        from app.models.user_model import User
        from app.repositories.ai_call_repository import AiCallRepository

        uid = db_session.query(User).filter(User.email == "tester@syslink.com").first().id
        chamada = AiCallRepository(db_session, uid).create(
            feature="assistente",
            provider="openrouter",
            model="nvidia/nemotron-3.5-lightning:free",
            status="ok",
            latency_ms=5,
        )
        assert chamada is not None

        fake_chat(LLMResult(content="Resposta.", call_id=chamada.id))
        thread_id = _pergunta(client).json()["thread_id"]

        voto = client.post(
            "/api/v1/llmops/feedback",
            json={"ai_call_id": chamada.id, "rating": "up"},
        )
        assert voto.status_code == 201

        thread = client.get(f"/api/v1/assistant/threads/{thread_id}").json()
        assert thread[-1]["call_id"] == chamada.id
        assert thread[-1]["rating"] == "up"

    def test_resposta_traz_call_id_para_o_botao(self, client, db_session, fake_chat):
        from app.models.user_model import User
        from app.repositories.ai_call_repository import AiCallRepository

        uid = db_session.query(User).filter(User.email == "tester@syslink.com").first().id
        chamada = AiCallRepository(db_session, uid).create(
            feature="assistente",
            provider="openrouter",
            model="nvidia/nemotron-3.5-lightning:free",
            status="ok",
            latency_ms=5,
        )
        fake_chat(LLMResult(content="Resposta.", call_id=chamada.id))
        body = _pergunta(client).json()
        assert body["call_ids"] == [chamada.id]


class TestWriteConfirmation:
    def test_proposal_does_not_change_lead(self, client, fake_chat):
        lead = _lead(client, status="Negociando")
        fake_chat(
            _tool(
                "propor_alteracao_lead",
                {"lead_id": lead["id"], "status": "Fechado"},
            ),
            _fala("Posso marcar o Iron Fitness como Fechado. Confirma?"),
        )
        res = _pergunta(client, "marca o Iron Fitness como fechado")
        assert res.status_code == 200
        pendente = res.json()["acao_pendente"]
        assert pendente["antes"] == {"status": "Negociando"}
        assert pendente["depois"] == {"status": "Fechado"}

        assert client.get(f"/api/v1/leads/{lead['id']}").json()["status"] == "Negociando"

    def test_confirm_applies_once(self, client, fake_chat):
        lead = _lead(client, status="Negociando")
        fake_chat(
            _tool("propor_alteracao_lead", {"lead_id": lead["id"], "status": "Fechado"}),
            _fala("Posso alterar."),
        )
        acao_id = _pergunta(client).json()["acao_pendente"]["acao_id"]

        confirmada = client.post(f"/api/v1/assistant/actions/{acao_id}/confirm")
        assert confirmada.status_code == 200
        assert confirmada.json()["status"] == "confirmada"
        assert client.get(f"/api/v1/leads/{lead['id']}").json()["status"] == "Fechado"

        de_novo = client.post(f"/api/v1/assistant/actions/{acao_id}/confirm")
        assert de_novo.status_code == 400

    def test_cancel_discards(self, client, fake_chat):
        lead = _lead(client, status="Negociando")
        fake_chat(
            _tool("propor_alteracao_lead", {"lead_id": lead["id"], "status": "Fechado"}),
            _fala("Posso alterar."),
        )
        acao_id = _pergunta(client).json()["acao_pendente"]["acao_id"]

        res = client.post(f"/api/v1/assistant/actions/{acao_id}/cancel")
        assert res.status_code == 200
        assert res.json()["status"] == "descartada"
        assert client.get(f"/api/v1/leads/{lead['id']}").json()["status"] == "Negociando"

    def test_foreign_action_returns_404(self, client, fake_chat, make_user):
        lead = _lead(client, status="Negociando")
        fake_chat(
            _tool("propor_alteracao_lead", {"lead_id": lead["id"], "status": "Fechado"}),
            _fala("Posso alterar."),
        )
        acao_id = _pergunta(client).json()["acao_pendente"]["acao_id"]

        outro = make_user("outro@syslink.com")
        res = client.post(
            f"/api/v1/assistant/actions/{acao_id}/confirm", headers=outro
        )
        assert res.status_code == 404
