"""Testes do RAG sobre a base de leads.

A chamada ao provedor de embeddings fica isolada em
`EmbeddingService._embed` — nenhum teste usa rede. Sem chave configurada
o sistema roda em modo lexical; os testes de busca vetorial instalam um
embedder falso determinístico.
"""
import json

import pytest

from app.services.embedding_service import EmbeddingService


def _reply_json(mensagem="Oi, tudo bem?") -> str:
    return json.dumps({"raciocinio": "etapa", "mensagem": mensagem})


@pytest.fixture()
def fake_chat(monkeypatch):
    """Substitui a chamada à OpenRouter e captura o system prompt."""

    def _install():
        captured: dict = {}

        async def _chat(self, system, messages):
            captured["system"] = system
            return _reply_json()

        monkeypatch.setattr(
            "app.services.message_service.MessageService._chat", _chat
        )
        return captured

    return _install


# Embedding falso de 3 dimensões: cada "assunto" vira um eixo.
# Prova o caminho vetorial sem rede e sem depender do modelo real.
_AXES = {
    "preco": {"caro", "salgado", "valor", "custa", "preço"},
    "pagina": {"link", "bio", "página", "site"},
}


def _fake_vector(texto: str) -> list[float]:
    palavras = set(texto.lower().replace(",", " ").split())
    vetor = [0.0, 0.0, 0.2]
    for indice, termos in enumerate(_AXES.values()):
        if palavras & termos:
            vetor[indice] = 1.0
    return vetor


@pytest.fixture()
def fake_embeddings(monkeypatch):
    """Liga o modo híbrido com um embedder determinístico (sem rede)."""
    from app.config import settings

    monkeypatch.setattr(settings, "embedding_api_key", "test-key")
    monkeypatch.setattr(settings, "embedding_dimensions", 3)

    async def _embed(self, texts):
        return [_fake_vector(t) for t in texts]

    monkeypatch.setattr(EmbeddingService, "_embed", _embed)


class TestEmbeddingPayload:
    """Corpo do POST ao provedor: a dimensão pedida é a da coluna `vector(N)`.

    Sem `dimensions`, um modelo nativo de 2048 devolve 2048 e o INSERT
    falha em `vector(1536)` (e o HNSW aceita no máximo 2000 dimensões).
    """

    def test_pede_a_dimensao_configurada(self, monkeypatch):
        from app.config import settings

        monkeypatch.setattr(settings, "embedding_dimensions", 1536)
        corpo = EmbeddingService(api_key="test-key")._payload(["texto"])

        assert corpo["dimensions"] == settings.embedding_dimensions == 1536
        assert corpo["model"] == settings.embedding_model
        assert corpo["input"] == ["texto"]

    def test_acompanha_a_dimensao_em_outro_valor(self, monkeypatch):
        from app.config import settings

        monkeypatch.setattr(settings, "embedding_dimensions", 512)
        corpo = EmbeddingService(model="meu/modelo")._payload(["a", "b"])

        assert corpo["dimensions"] == 512
        assert corpo["model"] == "meu/modelo"


def _make_lead(client, **campos) -> int:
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


class TestSearchEndpoint:
    def test_requires_auth(self, unauth_client):
        assert (
            unauth_client.post(
                "/api/v1/rag/search", json={"query": "academia"}
            ).status_code
            == 401
        )
        assert unauth_client.post("/api/v1/rag/reindex").status_code == 401

    def test_finds_lead_by_exact_term_without_embeddings(self, client):
        """Sem provedor de embedding a busca continua: modo lexical."""
        _make_lead(client)

        res = client.post("/api/v1/rag/search", json={"query": "Academia Iron"})

        assert res.status_code == 200
        body = res.json()
        assert body["modo"] == "lexical"
        assert body["results"]
        primeiro = body["results"][0]
        assert primeiro["nome"] == "Academia Iron"
        assert "@ironfitness" in primeiro["content"]
        assert primeiro["score_vetorial"] == 0.0

    def test_response_exposes_both_scores(self, client):
        _make_lead(client)
        res = client.post("/api/v1/rag/search", json={"query": "Iron Fitness"})
        item = res.json()["results"][0]
        assert item["score_lexical"] > 0
        assert item["score"] > 0

    def test_empty_result_is_ok(self, client):
        _make_lead(client)
        res = client.post(
            "/api/v1/rag/search", json={"query": "palavraquenaoexisteenada"}
        )
        assert res.status_code == 200
        assert res.json()["results"] == []

    def test_is_isolated_between_users(self, client, make_user):
        """Chunk de outro usuário nunca aparece (mesmo escopo do CRM)."""
        other = make_user("outro@syslink.com")
        _make_lead(client, nome="Lead Sigiloso", instagram="@sigilo")

        res = client.post("/api/v1/rag/search", json={"query": "Sigiloso"}, headers=other)
        assert res.json()["results"] == []

    def test_lead_id_scopes_the_search(self, client):
        _make_lead(client, nome="Academia Iron", instagram="@ironfitness")
        outro = _make_lead(client, nome="Studio Zen", instagram="@studiozen")

        res = client.post(
            "/api/v1/rag/search",
            json={"query": "Iron Fitness", "lead_id": outro},
        )
        assert res.status_code == 200
        assert all(
            item["lead_id"] == outro for item in res.json()["results"]
        )

    def test_unknown_lead_returns_404(self, client):
        res = client.post(
            "/api/v1/rag/search", json={"query": "academia", "lead_id": 999_999}
        )
        assert res.status_code == 404

    @pytest.mark.parametrize(
        "payload",
        [
            {"query": "a"},  # curto demais
            {"query": "ok", "k": 0},
            {"query": "ok", "k": 999},
            {"query": "ok", "lead_id": 0},
            {"query": "ok", "foo": 1},
        ],
    )
    def test_rejects_invalid_payload(self, client, payload):
        assert client.post("/api/v1/rag/search", json=payload).status_code == 422


class TestHybridRetrieval:
    """Com embeddings, achar por SIGNIFICADO (sem termo em comum)."""

    def _conversa(self, client, lead_id: int, texto: str) -> None:
        res = client.post(
            "/api/v1/messages",
            json={"autor": "cliente", "texto": texto, "lead_id": lead_id},
        )
        assert res.status_code == 201, res.json()

    def test_vector_hit_without_shared_words(self, client, fake_embeddings):
        lead = _make_lead(client, nome="Studio Zen", instagram="@studiozen")
        self._conversa(client, lead, "o valor ficou salgado, sem condições")
        # Consulta sem NENHUMA palavra em comum com o trecho indexado.
        res = client.post("/api/v1/rag/search", json={"query": "achei caro demais"})

        body = res.json()
        assert body["modo"] == "hibrido"
        assert body["results"], "o vizinho vetorial deveria ser recuperado"
        topo = body["results"][0]
        assert topo["source"] == "conversa"
        assert topo["score_vetorial"] > 0
        assert topo["score_lexical"] == 0.0

    def test_rrf_boosts_hits_found_by_both_searches(self, client, fake_embeddings):
        """Trecho achado pelas DUAS buscas sobe acima dos achados só por uma."""
        alvo = _make_lead(client, nome="Studio Zen", instagram="@studiozen")
        self._conversa(client, alvo, "o valor está caro para mim")

        res = client.post("/api/v1/rag/search", json={"query": "valor caro"})
        hits = res.json()["results"]
        assert hits[0]["lead_id"] == alvo
        assert hits[0]["score_vetorial"] > 0
        assert hits[0]["score_lexical"] > 0

    def test_modo_is_lexical_without_key(self, client):
        _make_lead(client)
        res = client.post("/api/v1/rag/search", json={"query": "Academia"})
        assert res.json()["modo"] == "lexical"


class TestReindex:
    def test_reindex_is_idempotent(self, client):
        _make_lead(client, nome="Academia Iron", instagram="@ironfitness")
        _make_lead(client, nome="Studio Zen", instagram="@studiozen")

        primeiro = client.post("/api/v1/rag/reindex").json()
        assert primeiro["leads"] == 2
        assert primeiro["chunks_alterados"] == 2  # 1 ficha por lead, sem conversa

        segundo = client.post("/api/v1/rag/reindex").json()
        assert segundo["chunks_alterados"] == 0, "hash igual não deve regravar"

    def test_new_message_creates_a_conversa_chunk(self, client):
        lead = _make_lead(client)
        client.post("/api/v1/rag/reindex")
        client.post(
            "/api/v1/messages",
            json={"autor": "cliente", "texto": "quero uma página nova", "lead_id": lead},
        )

        depois = client.post("/api/v1/rag/reindex").json()
        assert depois["chunks_alterados"] == 1  # só o bloco de conversa é novo

    def test_deleting_lead_removes_its_chunks(self, client):
        lead = _make_lead(client)
        client.post("/api/v1/rag/reindex")

        assert client.delete(f"/api/v1/leads/{lead}").status_code == 204
        # Nada sobrou para aquele lead; tabela de chunks não quebra a FK.
        assert client.post("/api/v1/rag/reindex").json()["chunks_alterados"] == 0


class TestCopilotContext:
    """O bloco do prompt agora é montado por retrieval."""

    def test_context_comes_from_the_index(self, client, fake_chat, fake_embeddings):
        captured = fake_chat()
        lead = _make_lead(client)

        client.post(
            "/api/v1/messages/reply",
            json={
                "mensagens": [{"autor": "cliente", "texto": "oi, tudo bem?"}],
                "lead_id": lead,
            },
        )

        system = captured["system"]
        assert "DADOS DO LEAD" in system
        assert "Academia Iron" in system
        assert "NÃO invente dados sobre o lead" in system

    def test_similar_cases_from_other_leads_are_included(
        self, client, fake_chat, fake_embeddings
    ):
        other = _make_lead(client, nome="Studio Zen", instagram="@studiozen")
        client.post(
            "/api/v1/messages",
            json={
                "autor": "cliente",
                "texto": "achei o valor salgado, sem condições",
                "lead_id": other,
            },
        )
        alvo = _make_lead(client, nome="Academia Iron", instagram="@ironfitness")
        captured = fake_chat()

        client.post(
            "/api/v1/messages/reply",
            json={
                "mensagens": [{"autor": "cliente", "texto": "achei caro demais"}],
                "lead_id": alvo,
            },
        )

        system = captured["system"]
        assert "CASOS SEMELHANTES DA BASE" in system
        assert "Studio Zen" in system
        # O caso recuperado é de OUTRO lead — a IA é instruída a não citá-lo.
        assert "são de OUTROS leads" in system

    def test_conversation_of_the_lead_is_not_reinjected_as_case(
        self, client, fake_chat, fake_embeddings
    ):
        """O histórico do lead já vai no transcript; não se repete como caso."""
        lead = _make_lead(client)
        client.post(
            "/api/v1/messages",
            json={"autor": "cliente", "texto": "valor caro demais", "lead_id": lead},
        )
        captured = fake_chat()

        client.post(
            "/api/v1/messages/reply",
            json={
                "mensagens": [{"autor": "cliente", "texto": "valor caro demais"}],
                "lead_id": lead,
            },
        )

        assert "CASOS SEMELHANTES DA BASE" not in captured["system"]

    def test_rag_failure_falls_back_to_plain_ficha(
        self, client, fake_chat, monkeypatch
    ):
        """Se o índice falhar, o prompt volta ao comportamento antigo."""
        from app.services.rag_service import RagService

        def _boom(self, lead, consulta):
            raise RuntimeError("banco de chunks fora")

        monkeypatch.setattr(RagService, "build_context_block", _boom)
        captured = fake_chat()
        lead = _make_lead(client)

        res = client.post(
            "/api/v1/messages/reply",
            json={
                "mensagens": [{"autor": "cliente", "texto": "oi"}],
                "lead_id": lead,
            },
        )

        assert res.status_code == 200
        assert "DADOS DO LEAD" in captured["system"]
        assert "Academia Iron" in captured["system"]


class TestIndexingCost:
    """O reply não pode reindexar nem reler a base inteira a cada mensagem."""

    def test_reply_does_not_resync_already_indexed_leads(
        self, client, fake_chat, monkeypatch
    ):
        from app.services.rag_service import RagService

        _make_lead(client, nome="Lead Antigo", instagram="@antigo")
        client.post("/api/v1/rag/reindex")  # base já indexada
        # Sem chunk: antes, a presença dele disparava reindexação da base toda.
        _make_lead(client, nome="Lead Fantasma", instagram="@fantasma")
        alvo = _make_lead(client, nome="Lead Novo", instagram="@novo")

        sincronizados: list[str] = []
        original = RagService.sync_lead

        async def _registra(self, lead, force_embed=False):
            sincronizados.append(lead.nome)
            return await original(self, lead, force_embed)

        monkeypatch.setattr(RagService, "sync_lead", _registra)
        captured = fake_chat()

        res = client.post(
            "/api/v1/messages/reply",
            json={
                "mensagens": [{"autor": "cliente", "texto": "oi, tudo bem?"}],
                "lead_id": alvo,
            },
        )

        assert res.status_code == 200
        # Alvo + só o que ainda não tinha índice. O lead JÁ indexado não
        # é relido, e não existe reindexação da base inteira.
        assert set(sincronizados) == {"Lead Novo", "Lead Fantasma"}
        assert "Lead Antigo" not in sincronizados
        assert "Lead Novo" in captured["system"]

    def test_reply_embeds_only_the_new_conversation_chunk(
        self, client, fake_chat, monkeypatch
    ):
        """Cada reply sincroniza o alvo: só o bloco de conversa novo é embedado."""
        from app.config import settings
        from app.services.embedding_service import EmbeddingService

        monkeypatch.setattr(settings, "embedding_api_key", "test-key")
        monkeypatch.setattr(settings, "embedding_dimensions", 3)

        embedados: list[str] = []

        async def _embed(self, texts):
            embedados.extend(texts)
            return [[float(len(t) % 7), 0.0, 1.0] for t in texts]

        monkeypatch.setattr(EmbeddingService, "_embed", _embed)
        fake_chat()
        lead = _make_lead(client)

        def _reply(texto: str) -> None:
            res = client.post(
                "/api/v1/messages/reply",
                json={
                    "mensagens": [{"autor": "cliente", "texto": texto}],
                    "lead_id": lead,
                },
            )
            assert res.status_code == 200, res.json()

        _reply("oi, tudo bem?")
        assert any(t.startswith("- Nome: ") for t in embedados)  # ficha

        embedados.clear()
        _reply("e o valor?")

        conversas = [t for t in embedados if t.startswith("Conversa com")]
        assert len(conversas) == 1, "um bloco de conversa por reply, não a base"
        assert "oi, tudo bem?" in conversas[0]
        # A ficha e os blocos antigos não voltam para o provedor de embedding.
        assert not any(t.startswith("- Nome: ") for t in embedados)

    async def test_backfill_only_indexes_leads_without_chunks(
        self, client, db_session, monkeypatch
    ):
        from app.models.user_model import User
        from app.services.rag_service import RagService

        _make_lead(client, nome="Lead Um", instagram="@um")
        _make_lead(client, nome="Lead Dois", instagram="@dois")
        user = db_session.query(User).first()
        service = RagService(db_session, user.id)

        sincronizados: list[str] = []
        original = RagService.sync_lead

        async def _registra(self, lead, force_embed=False):
            sincronizados.append(lead.nome)
            return await original(self, lead, force_embed)

        monkeypatch.setattr(RagService, "sync_lead", _registra)

        primeiro = await service.backfill_missing()
        assert primeiro["leads"] == 2
        assert sorted(sincronizados) == ["Lead Dois", "Lead Um"]

        sincronizados.clear()
        segundo = await service.backfill_missing()
        assert segundo == {"leads": 0, "chunks_alterados": 0, "embeddings": 0}
        assert sincronizados == [], "base em dia não deve ser relida"
