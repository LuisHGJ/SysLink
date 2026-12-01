"""Testes da telemetria de IA (LLMOps — fase 0).

Dois níveis:
- **unitário**: cálculo de custo e leitura de `usage`;
- **integração**: a API de verdade, trocando SÓ a camada HTTP
  (`LLMClient._http`). O caminho medido (tokens, custo, status,
  `request_id`, `prompt_version`) é o de produção — não o teste.

Nenhum teste usa rede: a resposta do provedor é um dublê e a "chave" é
falsa.
"""
import json

import pytest

from app.config import settings
from app.models.ai_call_model import AiCall
from app.models.user_model import User
from app.repositories.ai_call_repository import AiCallRepository
from app.services.embedding_service import EmbeddingService
from app.services.excavator_service import ExcavatorService
from app.services.llm_client import LLMClient, _preview
from app.services.llm_pricing import Price, cost_usd, default_price, extract_usage


# ── Dublês do provedor ────────────────────────────────────────────
class _Resposta:
    def __init__(self, corpo, status=200, texto=""):
        self._corpo = corpo
        self.status_code = status
        self.text = texto or json.dumps(corpo)

    def json(self):
        return self._corpo


class _HttpFalso:
    """Substitui o AsyncClient compartilhado e guarda o payload enviado."""

    def __init__(self, *respostas):
        self.respostas = list(respostas)
        self.chamadas: list[dict] = []

    async def post(self, url, headers=None, json=None, timeout=None):
        self.chamadas.append({"url": url, "json": json})
        if len(self.respostas) > 1:
            return self.respostas.pop(0)
        return self.respostas[0]


def _chat_body(mensagem="Oi! Tudo bem?", tokens=(120, 30)) -> dict:
    return {
        "choices": [
            {
                "message": {
                    "content": json.dumps(
                        {"raciocinio": "etapa do script", "mensagem": mensagem}
                    )
                }
            }
        ],
        "usage": {"prompt_tokens": tokens[0], "completion_tokens": tokens[1]},
    }


@pytest.fixture()
def ia_falsa(monkeypatch):
    """Instala o provedor falso no cliente de IA e libera a "chave"."""

    def _install(*respostas):
        http = _HttpFalso(*respostas)
        monkeypatch.setattr(LLMClient, "_http", lambda self: http)
        monkeypatch.setattr(settings, "openrouter_api_key", "test-key")
        return http

    return _install


def _reply(client, texto="oi, quanto custa?"):
    return client.post(
        "/api/v1/messages/reply",
        json={"mensagens": [{"autor": "cliente", "texto": texto}]},
    )


def _ultima_chamada(db) -> AiCall:
    return db.query(AiCall).order_by(AiCall.id.desc()).first()


# ── Preço e usage ─────────────────────────────────────────────────
class TestPricing:
    def test_modelo_free_custa_zero(self):
        """O Nemotron `:free` é US$ 0 — e isso precisa aparecer como 0."""
        preco = default_price("nvidia/nemotron-3.5-lightning:free")
        assert preco == Price(0.0, 0.0)
        assert cost_usd(1_000_000, 1_000_000, preco) == 0.0

    def test_custo_por_milhao_de_tokens(self):
        """1M de entrada + 1M de saída no preço do gpt-4o-mini."""
        assert cost_usd(1_000_000, 1_000_000, Price(0.15, 0.60)) == pytest.approx(0.75)

    def test_custo_fracionado(self):
        """120 in + 30 out: custo pequeno, mas não zero em modelo pago."""
        valor = cost_usd(120, 30, Price(0.15, 0.60))
        assert valor == pytest.approx(0.000036)

    def test_modelo_desconhecido_nao_tem_preco(self):
        """Sem preço o custo é 0 — e o service loga o warning."""
        assert default_price("provedor/modelo-novo") is None
        assert cost_usd(1000, 1000, None) == 0.0

    def test_extract_usage_ausente_nao_estoura(self):
        assert extract_usage({}) == (0, 0)
        assert extract_usage({"usage": None}) == (0, 0)

    def test_extract_usage_aceita_variantes(self):
        """OpenAI-compatible, provedor com input/output e strings."""
        assert extract_usage(
            {"usage": {"prompt_tokens": 5, "completion_tokens": 7}}
        ) == (5, 7)
        assert extract_usage(
            {"usage": {"input_tokens": "3", "output_tokens": "4"}}
        ) == (3, 4)


# ── Preview (PII) ─────────────────────────────────────────────────
class TestPreview:
    def test_desligado_nao_grava_nada(self, monkeypatch):
        monkeypatch.setattr(settings, "llmops_store_prompts", False)
        assert _preview("fale com joao@empresa.com") is None

    def test_ligado_redige_pii(self, monkeypatch):
        monkeypatch.setattr(settings, "llmops_store_prompts", True)
        texto = _preview("fale com joao@empresa.com")
        assert "joao@empresa.com" not in texto
        assert "[REDACTED_EMAIL]" in texto

    def test_ligado_trunca(self, monkeypatch):
        monkeypatch.setattr(settings, "llmops_store_prompts", True)
        monkeypatch.setattr(settings, "llmops_preview_chars", 10)
        assert len(_preview("x" * 500)) == 10


# ── Chamada do copiloto ───────────────────────────────────────────
class TestRegistroCopiloto:
    def test_grava_custo_tokens_e_request_id(self, client, ia_falsa, db_session):
        ia_falsa(_Resposta(_chat_body()))

        res = _reply(client)

        assert res.status_code == 200
        row = _ultima_chamada(db_session)
        assert row.feature == "copiloto"
        assert row.provider == "openrouter"
        assert row.status == "ok"
        assert row.tokens_in == 120
        assert row.tokens_out == 30
        assert float(row.cost_usd) == 0.0  # modelo :free
        # Mesmo id do header: é o que liga a chamada ao log/problem+json.
        assert row.request_id == res.headers["x-request-id"]
        assert row.request_id is not None
        # Prompt em uso identificado (hash do abordagem.md).
        assert row.prompt_version and len(row.prompt_version) == 12
        # A resposta devolve o id da chamada: é o que o 👍/👎 usa depois.
        assert res.json()["call_id"] == row.id
        assert row.prompt_preview is None  # desligado por padrão

    def test_payload_continua_igual_ao_de_antes(self, client, ia_falsa):
        http = ia_falsa(_Resposta(_chat_body()))
        _reply(client)

        enviado = http.chamadas[0]["json"]
        assert enviado["temperature"] == 0.4
        assert enviado["max_tokens"] == 1200
        assert enviado["reasoning"] == {"enabled": False}
        assert enviado["messages"][0]["role"] == "system"

    def test_chamada_pertence_ao_usuario_autenticado(self, client, ia_falsa, db_session):
        ia_falsa(_Resposta(_chat_body()))
        _reply(client)

        user = db_session.query(User).filter(User.email == "tester@syslink.com").one()
        assert _ultima_chamada(db_session).user_id == user.id

    def test_sem_usage_nao_quebra_a_resposta(self, client, ia_falsa, db_session):
        """Provedor que não manda `usage`: conta 0, não 502."""
        ia_falsa(_Resposta({"choices": _chat_body()["choices"]}))

        res = _reply(client)

        assert res.status_code == 200
        row = _ultima_chamada(db_session)
        assert row.tokens_in == 0 and row.tokens_out == 0
        assert row.status == "ok"

    def test_sem_chave_registra_erro_e_devolve_502(
        self, client, monkeypatch, db_session
    ):
        monkeypatch.setattr(settings, "openrouter_api_key", "")

        res = _reply(client)

        assert res.status_code == 502
        row = _ultima_chamada(db_session)
        assert row.status == "error"
        assert row.error_code == "missing_api_key"

    def test_erro_http_do_provedor_vira_502_e_registro(self, client, ia_falsa, db_session):
        ia_falsa(_Resposta({"error": "boom"}, status=500, texto="SEGREDO do provedor"))

        res = _reply(client)

        assert res.status_code == 502
        # Detalhe técnico fica no log; a resposta é segura.
        assert "SEGREDO" not in res.text
        row = _ultima_chamada(db_session)
        assert row.status == "error"
        assert row.http_status == 500
        assert row.error_code == "http_500"

    def test_retry_de_formato_marca_a_primeira_chamada(self, client, ia_falsa, db_session):
        """Primeira resposta em prosa → retry: o painel precisa enxergar isso."""
        ia_falsa(
            _Resposta({"choices": [{"message": {"content": "desculpe, não posso"}}]}),
            _Resposta(_chat_body()),
        )

        res = _reply(client)

        assert res.status_code == 200
        status = [r.status for r in db_session.query(AiCall).order_by(AiCall.id).all()]
        assert status == ["format_retry", "ok"]

    def test_guardrail_de_preco_marca_bloqueio(self, client, ia_falsa, db_session):
        client.put("/api/v1/settings", json={"preco": 97})
        ia_falsa(_Resposta(_chat_body("Fica R$ 500,00, fechado?")))

        res = _reply(client)

        assert res.status_code == 502
        row = _ultima_chamada(db_session)
        assert row.status == "guardrail_blocked"
        assert row.guardrail == "price_violation"

    def test_falha_de_telemetria_nao_derruba_a_resposta(
        self, client, ia_falsa, monkeypatch
    ):
        """Banco de telemetria fora do ar não pode custar a resposta ao usuário."""

        def _boom(self, **campos):
            raise RuntimeError("banco fora do ar")

        monkeypatch.setattr(AiCallRepository, "create", _boom)
        ia_falsa(_Resposta(_chat_body()))

        res = _reply(client)

        assert res.status_code == 200
        assert res.json()["mensagem"] == "Oi! Tudo bem?"


# ── Classificação do Escavador ────────────────────────────────────
def _perfil(indice: int) -> dict:
    return {
        "username": f"perfil{indice}",
        "fullName": f"Perfil {indice}",
        "biography": f"bio {indice}",
        "followersCount": 100,
        "isBusinessAccount": True,
        "businessCategoryName": "Restaurante",
    }


class TestRegistroClassificacao:
    async def test_chunks_gravam_batch_id(self, client, db_session, ia_falsa):
        classificacao = json.dumps(
            {
                "classificacoes": [
                    {"index": 0, "produto": "Sistema", "dificuldade": "Fácil", "confianca": 0.9}
                ]
            }
        )
        ia_falsa(
            _Resposta(
                {
                    "choices": [{"message": {"content": classificacao}}],
                    "usage": {"prompt_tokens": 40, "completion_tokens": 12},
                }
            )
        )
        # 15 perfis = 1 chunk (CLASSIFY_CHUNK_SIZE).
        service = ExcavatorService(AiCallRepository(db_session, 1))

        resultado = await service._ai_classify("restaurantes", [_perfil(i) for i in range(3)])

        assert resultado[0]["produto"] == "Sistema"
        row = db_session.query(AiCall).filter(AiCall.feature == "classificacao").one()
        assert row.batch_id == service.batch_id
        assert row.tokens_in == 40
        assert row.model == settings.ai_chat_model


# ── Embeddings do RAG ─────────────────────────────────────────────
class TestRegistroEmbedding:
    async def test_embedding_grava_tokens(self, client, db_session, monkeypatch):
        from app.services import llm_client as modulo

        class _Ctx:
            async def __aenter__(self):
                return _HttpFalso(
                    _Resposta(
                        {
                            "data": [{"index": 0, "embedding": [0.1, 0.2]}],
                            "usage": {"prompt_tokens": 7},
                        }
                    )
                )

            async def __aexit__(self, *args):
                return False

        monkeypatch.setattr(
            modulo.LLMClient, "_embed_http", lambda self, timeout: _Ctx()
        )
        service = EmbeddingService(
            api_key="test-key",
            base_url="http://fake.local/v1",
            model="text-embedding-3-small",
            recorder=AiCallRepository(db_session, 1),
        )

        vetores = await service.embed(["um texto"])

        assert vetores == [[0.1, 0.2]]
        row = db_session.query(AiCall).filter(AiCall.feature == "embedding").one()
        assert row.tokens_in == 7
        assert row.model == "text-embedding-3-small"
        # 7 tokens no preço de embeddings: custo minúsculo, porém não zero.
        assert float(row.cost_usd) > 0

    async def test_embedding_sem_usage_grava_zero(self, client, db_session, monkeypatch):
        """Provedor sem `usage`: 0 token, custo 0 — nunca estimar por palavra."""
        from app.services import llm_client as modulo

        class _Ctx:
            async def __aenter__(self):
                return _HttpFalso(
                    _Resposta({"data": [{"index": 0, "embedding": [0.1, 0.2]}]})
                )

            async def __aexit__(self, *args):
                return False

        monkeypatch.setattr(
            modulo.LLMClient, "_embed_http", lambda self, timeout: _Ctx()
        )
        service = EmbeddingService(
            api_key="test-key",
            base_url="http://fake.local/v1",
            model="text-embedding-3-small",
            recorder=AiCallRepository(db_session, 1),
        )

        vetores = await service.embed(["um texto bem maior que sete palavras aqui"])

        assert vetores == [[0.1, 0.2]]
        row = db_session.query(AiCall).filter(AiCall.feature == "embedding").one()
        assert row.tokens_in == 0
        assert float(row.cost_usd) == 0.0
