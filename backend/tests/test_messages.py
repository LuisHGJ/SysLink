"""Testes da geração de resposta de abordagem (copiloto de vendas).

A chamada à OpenRouter é isolada em `MessageService._chat` (mesmo padrão
do `_offline_tavily`): nenhum teste depende de rede ou de chave.
"""
import json

import pytest

from app.config import settings
from app.services.message_service import MessageService


@pytest.fixture()
def fake_chat(monkeypatch):
    """Instala um `_chat` falso que captura system/transcript e devolve `content`.

    Aceita uma string (sempre a mesma resposta em todas as chamadas) ou uma
    lista de strings — uma por chamada, repetindo a última quando a lista
    acaba. `captured["calls"]` conta as chamadas.
    """

    def _install(content) -> dict:
        captured: dict = {}
        seq = [content] if isinstance(content, str) else list(content)
        state = {"calls": 0}

        async def _chat(self, system, messages):
            captured["system"] = system
            captured["messages"] = messages
            state["calls"] += 1
            captured["calls"] = state["calls"]
            return seq[min(state["calls"] - 1, len(seq) - 1)]

        monkeypatch.setattr(MessageService, "_chat", _chat)
        return captured

    return _install


def _payload(*mensagens: tuple[str, str]) -> list[dict]:
    return [{"autor": autor, "texto": texto} for autor, texto in mensagens]


class TestReplyValidation:
    def test_requires_auth(self, unauth_client):
        res = unauth_client.post(
            "/api/v1/messages/reply",
            json={"mensagens": _payload(("cliente", "oi"))},
        )
        assert res.status_code == 401

    def test_rejects_empty_history(self, client):
        res = client.post("/api/v1/messages/reply", json={"mensagens": []})
        assert res.status_code == 422
        assert "conteúdo curto demais" in res.json()["detail"]

    def test_rejects_extra_field(self, client):
        res = client.post(
            "/api/v1/messages/reply",
            json={"mensagens": _payload(("cliente", "oi")), "foo": 1},
        )
        assert res.status_code == 422
        assert "campo não permitido" in res.json()["detail"]

    def test_last_message_must_be_from_client(self, client):
        """Histórico terminando com o vendedor não tem pergunta a responder."""
        res = client.post(
            "/api/v1/messages/reply",
            json={
                "mensagens": _payload(
                    ("cliente", "oi"),
                    ("vendedor", "oi! tudo bem?"),
                )
            },
        )
        assert res.status_code == 400
        assert "do cliente" in res.json()["detail"]

    def test_rejects_blank_client_message(self, client):
        res = client.post(
            "/api/v1/messages/reply",
            json={"mensagens": _payload(("cliente", "   "))},
        )
        assert res.status_code == 400


class TestReplyGeneration:
    def test_without_api_key_returns_502(self, client, monkeypatch):
        monkeypatch.setattr(settings, "openrouter_api_key", "")
        res = client.post(
            "/api/v1/messages/reply",
            json={"mensagens": _payload(("cliente", "oi"))},
        )
        assert res.status_code == 502
        assert "OPENROUTER_API_KEY" in res.json()["detail"]

    def test_success_returns_raciocinio_and_mensagem(self, client, fake_chat):
        fake_chat(
            json.dumps(
                {
                    "raciocinio": "Etapa de abertura: apresentar sem preço.",
                    "mensagem": "Oi! Vi que você é fotógrafo, topa ver uma página sua?",
                },
                ensure_ascii=False,
            )
        )
        res = client.post(
            "/api/v1/messages/reply",
            json={"mensagens": _payload(("cliente", "oi"))},
        )
        assert res.status_code == 200
        body = res.json()
        assert body["mensagem"].startswith("Oi!")
        assert "abertura" in body["raciocinio"]

    def test_maps_roles_and_context_in_prompt(self, client, fake_chat):
        """Transcript: cliente→user, vendedor→assistant; contexto vai no system."""
        captured = fake_chat(
            json.dumps({"raciocinio": "ok", "mensagem": "Mensagem de teste."})
        )
        client.put("/api/v1/settings", json={"preco": 97, "nome_vendedor": "Luis"})
        res = client.post(
            "/api/v1/messages/reply",
            json={
                "mensagens": _payload(
                    ("cliente", "oi"),
                    ("vendedor", "oi, tudo bem?"),
                    ("cliente", "quanto custa?"),
                )
            },
        )
        assert res.status_code == 200
        assert [m["role"] for m in captured["messages"]] == [
            "user",
            "assistant",
            "user",
        ]
        assert captured["messages"][-1]["content"] == "quanto custa?"
        # Contexto inteiro + dados do vendedor no system prompt.
        assert "ETAPAS DA ABORDAGEM" in captured["system"]
        assert "Preço do site de bio: R$ 97,00" in captured["system"]
        assert "Nome: Luis" in captured["system"]

    def test_price_format_is_pt_br(self, client, fake_chat):
        captured = fake_chat(
            json.dumps({"raciocinio": "ok", "mensagem": "Teste."})
        )
        client.put("/api/v1/settings", json={"preco": 1200.5})
        client.post(
            "/api/v1/messages/reply",
            json={"mensagens": _payload(("cliente", "oi"))},
        )
        assert "Preço do site de bio: R$ 1.200,50" in captured["system"]

    def test_broken_json_returns_502_even_after_retry(self, client, fake_chat):
        """JSON truncado (começa com `{` mas não fecha) não vira fallback."""
        captured = fake_chat('{"raciocinio": "Etapa.", "mensagem": "Oi"')
        res = client.post(
            "/api/v1/messages/reply",
            json={"mensagens": _payload(("cliente", "oi"))},
        )
        assert res.status_code == 502
        assert "formato inválido" in res.json()["detail"]
        assert captured["calls"] == 2

    def test_pure_prose_is_retried_with_format_reminder(self, client, fake_chat):
        """1ª resposta em prosa pura → retry com lembrete de formato → 200."""
        valid = json.dumps(
            {"raciocinio": "Descoberta.", "mensagem": "O que você quer na página?"}
        )
        captured = fake_chat(["desculpe, não posso ajudar", valid])
        res = client.post(
            "/api/v1/messages/reply",
            json={"mensagens": _payload(("cliente", "oi"))},
        )
        assert res.status_code == 200
        assert res.json()["mensagem"] == "O que você quer na página?"
        assert captured["calls"] == 2
        assert "LEMBRETE" in captured["system"]

    def test_pure_prose_after_retry_becomes_the_message(self, client, fake_chat):
        """Se o retry também vier em prosa, a prosa vira a mensagem (sem `{`)."""
        captured = fake_chat("Oi! Tudo bem? Quero entender o que você precisa.")
        res = client.post(
            "/api/v1/messages/reply",
            json={"mensagens": _payload(("cliente", "oi"))},
        )
        assert res.status_code == 200
        assert res.json()["mensagem"].startswith("Oi! Tudo bem?")
        assert res.json()["raciocinio"] == ""
        assert captured["calls"] == 2

    def test_empty_response_returns_502(self, client, fake_chat):
        fake_chat("")
        res = client.post(
            "/api/v1/messages/reply",
            json={"mensagens": _payload(("cliente", "oi"))},
        )
        assert res.status_code == 502
        assert "formato inválido" in res.json()["detail"]


class TestPriceGuardrail:
    """Nenhuma mensagem com valor fora do configurado chega ao vendedor."""

    def test_wrong_price_is_rejected(self, client, fake_chat):
        fake_chat(
            json.dumps({"raciocinio": "Fechamento.", "mensagem": "São R$ 79,00."})
        )
        client.put("/api/v1/settings", json={"preco": 97})
        res = client.post(
            "/api/v1/messages/reply",
            json={"mensagens": _payload(("cliente", "oi"))},
        )
        assert res.status_code == 502
        assert "preço configurado" in res.json()["detail"]

    def test_right_price_is_allowed(self, client, fake_chat):
        fake_chat(
            json.dumps(
                {"raciocinio": "Fechamento.", "mensagem": "São R$ 97,00, fechado?"}
            )
        )
        client.put("/api/v1/settings", json={"preco": 97})
        res = client.post(
            "/api/v1/messages/reply",
            json={"mensagens": _payload(("cliente", "oi"))},
        )
        assert res.status_code == 200
        assert "R$ 97,00" in res.json()["mensagem"]

    def test_any_price_is_rejected_when_none_configured(self, client, fake_chat):
        fake_chat(
            json.dumps({"raciocinio": "Abertura.", "mensagem": "Custa só R$ 50."})
        )
        res = client.post(
            "/api/v1/messages/reply",
            json={"mensagens": _payload(("cliente", "oi"))},
        )
        assert res.status_code == 502
        assert "preço configurado" in res.json()["detail"]

    def test_no_price_configured_allows_value_free_message(self, client, fake_chat):
        fake_chat(
            json.dumps(
                {
                    "raciocinio": "Descoberta.",
                    "mensagem": "O que você quer colocar na página?",
                }
            )
        )
        res = client.post(
            "/api/v1/messages/reply",
            json={"mensagens": _payload(("cliente", "oi"))},
        )
        assert res.status_code == 200

    def test_violation_in_raciocinio_also_rejected(self, client, fake_chat):
        """Nem o raciocínio (interno) pode sugerir desconto fora do preço."""
        fake_chat(
            json.dumps(
                {
                    "raciocinio": "Oferecer desconto de R$ 20.",
                    "mensagem": "Consigo fazer por um valor especial.",
                }
            )
        )
        client.put("/api/v1/settings", json={"preco": 97})
        res = client.post(
            "/api/v1/messages/reply",
            json={"mensagens": _payload(("cliente", "oi"))},
        )
        assert res.status_code == 502

    def test_installment_breakdown_is_rejected(self, client, fake_chat):
        """3x de R$ 32,33 não fecha com R$ 97 → bloqueado."""
        fake_chat(
            json.dumps(
                {
                    "raciocinio": "Fechamento.",
                    "mensagem": "Dá em 3x de R$ 32,33.",
                }
            )
        )
        client.put("/api/v1/settings", json={"preco": 97})
        res = client.post(
            "/api/v1/messages/reply",
            json={"mensagens": _payload(("cliente", "oi"))},
        )
        assert res.status_code == 502


def _make_lead(client, **campos) -> int:
    """Cria um lead pela API e devolve o id."""
    body = {
        "nome": "Academia Iron",
        "empresa": "Iron Fitness",
        "instagram": "@ironfitness",
        "produto": "Sistema",
        "dificuldade": "Médio",
    }
    body.update(campos)
    res = client.post("/api/v1/leads", json=body)
    assert res.status_code == 201, res.json()
    return res.json()["id"]


class TestLeadContext:
    """`lead_id` injeta a ficha do lead no prompt (botão da tabela de leads)."""

    def test_lead_ficha_goes_into_system_prompt(self, client, fake_chat):
        captured = fake_chat(
            json.dumps({"raciocinio": "ok", "mensagem": "Oi, tudo bem?"})
        )
        lead_id = _make_lead(client)

        res = client.post(
            "/api/v1/messages/reply",
            json={
                "mensagens": _payload(("cliente", "oi")),
                "lead_id": lead_id,
            },
        )

        assert res.status_code == 200
        system = captured["system"]
        assert "DADOS DO LEAD" in system
        assert "Academia Iron" in system
        assert "@ironfitness" in system
        assert "Sistema" in system
        assert "Iron Fitness" in system

    def test_without_lead_id_there_is_no_lead_block(self, client, fake_chat):
        captured = fake_chat(
            json.dumps({"raciocinio": "ok", "mensagem": "Oi, tudo bem?"})
        )
        res = client.post(
            "/api/v1/messages/reply",
            json={"mensagens": _payload(("cliente", "oi"))},
        )
        assert res.status_code == 200
        assert "DADOS DO LEAD" not in captured["system"]

    def test_unknown_lead_returns_404(self, client, fake_chat):
        fake_chat(json.dumps({"raciocinio": "ok", "mensagem": "Oi"}))
        res = client.post(
            "/api/v1/messages/reply",
            json={"mensagens": _payload(("cliente", "oi")), "lead_id": 999_999},
        )
        assert res.status_code == 404

    def test_lead_of_another_user_returns_404(self, client, make_user, fake_chat):
        """Lead alheio não vira contexto (mesmo escopo do CRM)."""
        other = make_user("outro@syslink.com")
        res = client.post(
            "/api/v1/leads",
            json={
                "nome": "Lead Alheio",
                "instagram": "@alheio",
                "produto": "Portfólio",
                "dificuldade": "Fácil",
            },
            headers=other,
        )
        other_lead = res.json()["id"]

        fake_chat(json.dumps({"raciocinio": "ok", "mensagem": "Oi"}))
        res = client.post(
            "/api/v1/messages/reply",
            json={"mensagens": _payload(("cliente", "oi")), "lead_id": other_lead},
        )
        assert res.status_code == 404

    @pytest.mark.parametrize("lead_id", [0, -1, "abc"])
    def test_invalid_lead_id_is_rejected(self, client, lead_id):
        res = client.post(
            "/api/v1/messages/reply",
            json={"mensagens": _payload(("cliente", "oi")), "lead_id": lead_id},
        )
        assert res.status_code == 422

    def test_lead_block_tells_ai_not_to_invent_data(self, client, fake_chat):
        captured = fake_chat(
            json.dumps({"raciocinio": "ok", "mensagem": "Oi, tudo bem?"})
        )
        lead_id = _make_lead(client)
        client.post(
            "/api/v1/messages/reply",
            json={"mensagens": _payload(("cliente", "oi")), "lead_id": lead_id},
        )
        assert "NÃO invente dados sobre o lead" in captured["system"]


def _reply_json(raciocinio="Etapa 1", mensagem="Oi, tudo bem?") -> str:
    return json.dumps({"raciocinio": raciocinio, "mensagem": mensagem})


class TestConversationHistory:
    """Histórico da conversa persistido por lead (sobrevive ao reload)."""

    def test_requires_auth(self, unauth_client):
        lead_id = 1
        assert unauth_client.get(f"/api/v1/messages/lead/{lead_id}").status_code == 401
        assert unauth_client.post("/api/v1/messages", json={"autor": "cliente"}).status_code == 401
        assert unauth_client.delete(f"/api/v1/messages/lead/{lead_id}").status_code == 401

    def test_unknown_lead_returns_404(self, client):
        res = client.get("/api/v1/messages/lead/999999")
        assert res.status_code == 404
        assert "Lead não encontrado" in res.json()["detail"]

    def test_lead_of_another_user_returns_404(self, client, make_user):
        """Histórico alheio não é listado (mesmo escopo do CRM)."""
        other = make_user("outro@syslink.com")
        lead = client.post(
            "/api/v1/leads",
            json={
                "nome": "Academia Iron",
                "produto": "Sistema",
                "dificuldade": "Médio",
            },
        ).json()["id"]

        res = client.get(f"/api/v1/messages/lead/{lead}", headers=other)
        assert res.status_code == 404

    def test_empty_conversation_returns_empty_list(self, client):
        lead_id = _make_lead(client)
        res = client.get(f"/api/v1/messages/lead/{lead_id}")
        assert res.status_code == 200
        assert res.json() == []

    def test_reply_persists_client_and_suggestion(self, client, fake_chat):
        fake_chat(_reply_json("Abertura cordial", "Oi, tudo bem?"))
        lead_id = _make_lead(client)

        res = client.post(
            "/api/v1/messages/reply",
            json={"mensagens": _payload(("cliente", "bom dia!")), "lead_id": lead_id},
        )
        assert res.status_code == 200

        hist = client.get(f"/api/v1/messages/lead/{lead_id}").json()
        assert [(m["autor"], m["texto"]) for m in hist] == [
            ("cliente", "bom dia!"),
            ("vendedor", "Oi, tudo bem?"),
        ]
        assert hist[0]["raciocinio"] is None
        assert hist[1]["raciocinio"] == "Abertura cordial"

    def test_second_reply_extends_history_in_order(self, client, fake_chat):
        fake_chat(_reply_json())
        lead_id = _make_lead(client)

        for texto in ("primeira fala", "segunda fala"):
            client.post(
                "/api/v1/messages/reply",
                json={
                    "mensagens": _payload(("cliente", texto)),
                    "lead_id": lead_id,
                },
            )

        hist = client.get(f"/api/v1/messages/lead/{lead_id}").json()
        assert [m["autor"] for m in hist] == [
            "cliente",
            "vendedor",
            "cliente",
            "vendedor",
        ]
        assert [m["texto"] for m in hist if m["autor"] == "cliente"] == [
            "primeira fala",
            "segunda fala",
        ]

    def test_reply_without_lead_is_not_persisted(self, client, fake_chat):
        """Chat avulsa (sem lead) continua sem histórico — histórico é POR LEAD."""
        fake_chat(_reply_json())
        res = client.post(
            "/api/v1/messages/reply",
            json={"mensagens": _payload(("cliente", "oi"))},
        )
        assert res.status_code == 200
        assert client.get("/api/v1/messages/lead/1").status_code == 404

    def test_save_message_stores_with_lead(self, client):
        lead_id = _make_lead(client)
        res = client.post(
            "/api/v1/messages",
            json={
                "autor": "vendedor",
                "texto": "Oi, tudo bem? Posso fazer a página de vocês?",
                "lead_id": lead_id,
                "raciocinio": "Etapa 1",
            },
        )
        assert res.status_code == 201
        assert res.json() == {
            "autor": "vendedor",
            "texto": "Oi, tudo bem? Posso fazer a página de vocês?",
            "raciocinio": "Etapa 1",
            # Mensagem sem IA por trás (abertura por script): sem chamada
            # para avaliar e, portanto, sem voto.
            "call_id": None,
            "rating": None,
        }

        hist = client.get(f"/api/v1/messages/lead/{lead_id}").json()
        assert len(hist) == 1
        assert hist[0]["raciocinio"] == "Etapa 1"

    def test_save_message_rejects_unknown_lead(self, client):
        res = client.post(
            "/api/v1/messages",
            json={"autor": "cliente", "texto": "oi", "lead_id": 999999},
        )
        assert res.status_code == 404

    def test_save_message_rejects_invalid_payload(self, client):
        lead_id = _make_lead(client)
        # campo fora do schema
        res = client.post(
            "/api/v1/messages",
            json={"autor": "cliente", "texto": "oi", "lead_id": lead_id, "foo": 1},
        )
        assert res.status_code == 422
        # autor fora do enum
        res = client.post(
            "/api/v1/messages",
            json={"autor": "ia", "texto": "oi", "lead_id": lead_id},
        )
        assert res.status_code == 422
        # lead_id inválido (mesma regra do /reply)
        res = client.post(
            "/api/v1/messages",
            json={"autor": "cliente", "texto": "oi", "lead_id": 0},
        )
        assert res.status_code == 422

    def test_saving_same_message_twice_does_not_duplicate(self, client):
        """StrictMode/duplo clique reenviam a abertura — ela não duplica."""
        lead_id = _make_lead(client)
        payload = {"autor": "vendedor", "texto": "Oi, tudo bem?", "lead_id": lead_id}

        first = client.post("/api/v1/messages", json=payload)
        second = client.post("/api/v1/messages", json=payload)

        assert first.status_code == 201
        assert second.status_code == 201
        assert first.json() == second.json()
        assert len(client.get(f"/api/v1/messages/lead/{lead_id}").json()) == 1

    def test_history_is_isolated_between_users(self, client, make_user):
        other = make_user("outro@syslink.com")
        lead_id = _make_lead(client)
        client.post(
            "/api/v1/messages",
            json={"autor": "cliente", "texto": "sigilo", "lead_id": lead_id},
        )

        # dono vê, o outro nem o lead vê (404, não lista vazio)
        assert len(client.get(f"/api/v1/messages/lead/{lead_id}").json()) == 1
        assert (
            client.get(f"/api/v1/messages/lead/{lead_id}", headers=other).status_code
            == 404
        )

    def test_delete_clears_conversation(self, client, fake_chat):
        fake_chat(_reply_json())
        lead_id = _make_lead(client)
        # Instagram diferente: `create_lead` reutiliza o lead de mesmo @.
        outro_id = _make_lead(client, nome="Outro Lead", instagram="@outrolead")
        client.post(
            "/api/v1/messages/reply",
            json={"mensagens": _payload(("cliente", "oi")), "lead_id": lead_id},
        )
        save_res = client.post(
            "/api/v1/messages",
            json={"autor": "cliente", "texto": "de outra conversa", "lead_id": outro_id},
        )
        assert save_res.status_code == 201, save_res.json()

        res = client.delete(f"/api/v1/messages/lead/{lead_id}")
        assert res.status_code == 204
        # conversa do lead alvo some; a do outro lead continua intacta
        assert client.get(f"/api/v1/messages/lead/{lead_id}").json() == []
        assert len(client.get(f"/api/v1/messages/lead/{outro_id}").json()) == 1

    def test_delete_unknown_lead_returns_404(self, client):
        assert client.delete("/api/v1/messages/lead/999999").status_code == 404

    def test_persist_failure_does_not_break_reply(self, client, fake_chat, monkeypatch):
        """Histórico é melhor-esforço: banco falhou → a resposta ainda sai."""
        from app.repositories.message_repository import MessageRepository

        fake_chat(_reply_json())
        lead_id = _make_lead(client)

        def _boom(self, itens):
            raise RuntimeError("banco fora")

        monkeypatch.setattr(MessageRepository, "create_many", _boom)
        res = client.post(
            "/api/v1/messages/reply",
            json={"mensagens": _payload(("cliente", "oi")), "lead_id": lead_id},
        )
        assert res.status_code == 200
        assert res.json()["mensagem"] == "Oi, tudo bem?"


class TestConversationsList:
    """`GET /messages/conversations` — quem entra no painel de leads da Abordagem."""

    def test_requires_auth(self, unauth_client):
        assert (
            unauth_client.get("/api/v1/messages/conversations").status_code == 401
        )

    def test_lead_without_history_is_not_listed(self, client):
        _make_lead(client)  # lead existe, mas nunca conversou
        res = client.get("/api/v1/messages/conversations")
        assert res.status_code == 200
        assert res.json() == []

    def test_lists_lead_with_history(self, client, fake_chat):
        fake_chat(_reply_json())
        lead_id = _make_lead(client)
        client.post(
            "/api/v1/messages/reply",
            json={"mensagens": _payload(("cliente", "oi")), "lead_id": lead_id},
        )

        items = client.get("/api/v1/messages/conversations").json()
        assert len(items) == 1
        item = items[0]
        assert item["lead_id"] == lead_id
        assert item["nome"] == "Academia Iron"
        assert item["empresa"] == "Iron Fitness"
        assert item["instagram"] == "@ironfitness"
        assert item["produto"] == "Sistema"
        assert item["status"] == "Não contatado"
        assert item["total"] == 2  # fala do cliente + sugestão
        assert item["ultima_em"] is not None

    def test_most_recent_conversation_comes_first(self, client):
        primeiro = _make_lead(client, instagram="@primeiro")
        segundo = _make_lead(client, instagram="@segundo")
        client.post(
            "/api/v1/messages",
            json={"autor": "cliente", "texto": "primeira", "lead_id": primeiro},
        )
        client.post(
            "/api/v1/messages",
            json={"autor": "cliente", "texto": "segunda", "lead_id": segundo},
        )

        items = client.get("/api/v1/messages/conversations").json()
        assert [i["lead_id"] for i in items] == [segundo, primeiro]
        assert [i["total"] for i in items] == [1, 1]

    def test_messages_without_lead_are_not_a_conversation(self, client):
        _make_lead(client)
        client.post("/api/v1/messages", json={"autor": "cliente", "texto": "avulsa"})
        assert client.get("/api/v1/messages/conversations").json() == []

    def test_is_isolated_between_users(self, client, make_user):
        other = make_user("outro@syslink.com")
        lead_id = _make_lead(client)
        client.post(
            "/api/v1/messages",
            json={"autor": "cliente", "texto": "oi", "lead_id": lead_id},
        )

        assert len(client.get("/api/v1/messages/conversations").json()) == 1
        assert client.get("/api/v1/messages/conversations", headers=other).json() == []

    def test_deleting_lead_with_history_does_not_break(self, client, fake_chat):
        """Lead com conversa é apagado junto do histórico (FK sem CASCADE)."""
        fake_chat(_reply_json())
        lead_id = _make_lead(client)
        client.post(
            "/api/v1/messages/reply",
            json={"mensagens": _payload(("cliente", "oi")), "lead_id": lead_id},
        )

        res = client.delete(f"/api/v1/leads/{lead_id}")
        assert res.status_code == 204
        assert client.get("/api/v1/messages/conversations").json() == []
        assert client.get(f"/api/v1/messages/lead/{lead_id}").status_code == 404
