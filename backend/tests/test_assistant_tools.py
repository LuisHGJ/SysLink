"""Testes das ferramentas do assistente (registro, escopo e limites).

Rodam direto no `ToolRegistry`, sem modelo: é onde dá para provar que uma
ferramenta nunca alcança dado de outro usuário e que a escrita só cria
proposta.
"""
import asyncio

import pytest

from app.repositories.assistant_repository import AssistantRepository
from app.repositories.lead_repository import LeadRepository
from app.repositories.message_repository import MessageRepository
from app.services.assistant_tools import ToolRegistry
from app.services.rag_service import RagService

EMAIL = "tester@syslink.com"


def _run(coro):
    return asyncio.run(coro)


@pytest.fixture()
def uid(db_session):
    from app.models.user_model import User

    return db_session.query(User).filter(User.email == EMAIL).first().id


@pytest.fixture()
def registry(db_session, uid):
    return ToolRegistry(
        LeadRepository(db_session, uid),
        MessageRepository(db_session, uid),
        RagService(db_session, uid),
        AssistantRepository(db_session, uid),
    )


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


class TestRegistry:
    def test_specs_expose_openai_tools(self, registry):
        nomes = {tool["function"]["name"] for tool in registry.specs()}
        assert {
            "buscar_leads",
            "obter_lead",
            "listar_conversas",
            "ler_conversa",
            "abrir_funil",
            "buscar_conhecimento",
            "propor_alteracao_lead",
        } == nomes
        assert all(t["type"] == "function" for t in registry.specs())

    def test_unknown_tool_returns_error(self, registry):
        payload, resumo, ok = _run(registry.execute("dropar_tabela", {}))
        assert ok is False
        assert "desconhecida" in payload["erro"]

    def test_invalid_enum_returns_helpful_error(self, registry):
        payload, _, ok = _run(registry.execute("buscar_leads", {"status": "Fechados"}))
        assert ok is False
        assert payload["detalhes"]


class TestReadTools:
    def test_buscar_leads_filters_and_counts(self, client, registry):
        _lead(client, nome="Iron Fitness")
        _lead(client, nome="Studio Bella", produto="Portfólio", status="Fechado")

        payload, resumo, ok = _run(
            registry.execute(
                "buscar_leads",
                {
                    "produto": "Link Tree",
                    "status_excluir": ["Fechado", "Finalizado"],
                },
            )
        )
        assert ok is True
        assert payload["total"] == 1
        assert payload["leads"][0]["nome"] == "Iron Fitness"
        assert "1 de 1 leads" in resumo

    def test_buscar_leads_is_isolated_between_users(self, client, registry, make_user):
        _lead(client, nome="Meu Lead")
        outro = make_user("outro@syslink.com")
        res = client.post(
            "/api/v1/leads",
            headers=outro,
            json={
                "nome": "Lead Alheio",
                "produto": "Sistema",
                "dificuldade": "Médio",
                "status": "Negociando",
            },
        )
        assert res.status_code == 201

        payload, _, _ = _run(registry.execute("buscar_leads", {"limite": 20}))
        nomes = [lead["nome"] for lead in payload["leads"]]
        assert "Meu Lead" in nomes
        assert "Lead Alheio" not in nomes

    def test_obter_lead_by_name(self, client, registry):
        lead = _lead(client, nome="Studio Bella")
        payload, resumo, ok = _run(registry.execute("obter_lead", {"nome": "Bella"}))
        assert ok is True
        assert payload["id"] == lead["id"]
        assert resumo == "Studio Bella"

    def test_obter_lead_alheio_nao_existe(self, client, registry, make_user):
        outro = make_user("outro@syslink.com")
        res = client.post(
            "/api/v1/leads",
            headers=outro,
            json={
                "nome": "Secreto",
                "produto": "Sistema",
                "dificuldade": "Médio",
                "status": "Negociando",
            },
        )
        lead_id = res.json()["id"]
        payload, _, ok = _run(registry.execute("obter_lead", {"lead_id": lead_id}))
        assert ok is False
        assert "não encontrado" in payload["erro"].lower()

    def test_ler_conversa_e_limite(self, client, registry):
        lead = _lead(client)
        for autor, texto in (("cliente", "quanto custa?"), ("vendedor", "R$ 97,00")):
            saved = client.post(
                "/api/v1/messages",
                json={"autor": autor, "texto": texto, "lead_id": lead["id"]},
            )
            assert saved.status_code == 201

        payload, _, ok = _run(
            registry.execute("ler_conversa", {"lead_id": lead["id"], "max_mensagens": 10})
        )
        assert ok is True
        assert [m["autor"] for m in payload["mensagens"]] == ["cliente", "vendedor"]

    def test_ler_conversa_vazia(self, client, registry):
        lead = _lead(client)
        payload, _, ok = _run(registry.execute("ler_conversa", {"lead_id": lead["id"]}))
        assert ok is False
        assert "conversa" in payload["erro"].lower()

    def test_abrir_funil(self, client, registry):
        _lead(client, nome="A", status="Fechado")
        _lead(client, nome="B", status="Negociando")
        _lead(client, nome="C", status="Negociando")

        payload, _, ok = _run(registry.execute("abrir_funil", {"agrupar_por": "status"}))
        assert ok is True
        assert payload["total_leads"] == 3
        por_status = {g["chave"]: g["total"] for g in payload["grupos"]}
        assert por_status["Negociando"] == 2
        assert por_status["Fechado"] == 1

    def test_buscar_conhecimento_lexical(self, client, registry):
        _lead(client, nome="Studio Bella", empresa="Bella Fotografia")
        payload, _, ok = _run(
            registry.execute("buscar_conhecimento", {"consulta": "Studio Bella"})
        )
        assert ok is True
        assert payload["trechos"]
        assert payload["trechos"][0]["nome"] == "Studio Bella"


class TestWriteTool:
    def test_propoe_sem_alterar(self, client, registry, db_session):
        lead = _lead(client, status="Negociando")
        payload, resumo, ok = _run(
            registry.execute(
                "propor_alteracao_lead",
                {"lead_id": lead["id"], "status": "Fechado"},
            )
        )
        assert ok is True
        pendente = payload["acao_pendente"]
        assert pendente["antes"] == {"status": "Negociando"}
        assert pendente["depois"] == {"status": "Fechado"}
        assert "Fechado" in resumo

        # O lead continua intacto: proposta não é escrita.
        atual = client.get(f"/api/v1/leads/{lead['id']}").json()
        assert atual["status"] == "Negociando"

    def test_propoe_sem_mudanca_real(self, client, registry):
        lead = _lead(client, status="Fechado")
        payload, _, ok = _run(
            registry.execute(
                "propor_alteracao_lead",
                {"lead_id": lead["id"], "status": "Fechado"},
            )
        )
        assert ok is False
        assert "Nada a alterar" in payload["erro"]
