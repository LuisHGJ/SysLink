"""Testes do cliente de IA no caminho de tool calling.

O foco é o contrato novo sem quebrar o antigo: `chat()` passa a devolver
`tool_calls` e aceitar `base_url`/`api_key` de outro provedor, enquanto as
chamadas que só usam `content` continuam idênticas.
"""
import asyncio
import json

from app.services.llm_client import LLMClient


class _Resp:
    def __init__(self, payload: dict, status: int = 200):
        self.status_code = status
        self._payload = payload
        self.text = json.dumps(payload)

    def json(self) -> dict:
        return self._payload


class _Http:
    """Captura a requisição e devolve a resposta preparada."""

    def __init__(self, resp: _Resp):
        self.resp = resp
        self.calls: list[dict] = []

    async def post(self, url, **kwargs):
        self.calls.append({"url": url, **kwargs})
        return self.resp


def _resposta(mensagem: dict, finish: str = "stop") -> _Resp:
    return _Resp(
        {
            "choices": [{"message": mensagem, "finish_reason": finish}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 20},
        }
    )


def _client(resp: _Resp) -> tuple[LLMClient, _Http]:
    http = _Http(resp)
    return LLMClient(http_getter=lambda: http), http


class _Recorder:
    """Captura os campos que iriam para `ai_calls`, sem banco."""

    user_id = None
    db = None

    def __init__(self):
        self.campos: dict | None = None

    def price_for(self, model):
        return None

    def create(self, **campos):
        self.campos = campos
        return None


class TestProviderDerivation:
    """O `provider` gravado tem de refletir a base URL, não um rótulo fixo."""

    def _chat(self, base_url: str | None):
        http = _Http(_resposta({"content": "ok"}))
        rec = _Recorder()
        asyncio.run(
            LLMClient(rec, http_getter=lambda: http).chat(
                feature="assistente",
                messages=[{"role": "user", "content": "oi"}],
                api_key="teste",
                base_url=base_url,
            )
        )
        assert rec.campos is not None
        return rec.campos["provider"]

    def test_base_url_padrao_grava_openrouter(self):
        assert self._chat(None) == "openrouter"

    def test_base_url_da_openrouter_grava_openrouter(self):
        assert self._chat("https://openrouter.ai/api/v1") == "openrouter"

    def test_base_url_customizada_grava_custom(self):
        assert self._chat("https://ia.exemplo/v1") == "custom"


class TestToolCalls:
    def test_parses_tool_call_and_keeps_raw_arguments(self):
        client, _ = _client(
            _resposta(
                {
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "call_1",
                            "type": "function",
                            "function": {
                                "name": "buscar_leads",
                                "arguments": '{"produto": "Link Tree"}',
                            },
                        }
                    ],
                },
                finish="tool_calls",
            )
        )
        result = asyncio.run(
            client.chat(
                feature="assistente",
                messages=[{"role": "user", "content": "quais leads?"}],
                api_key="teste",
                base_url="https://openrouter.ai/api/v1",
            )
        )
        assert result.content == ""
        assert result.finish_reason == "tool_calls"
        assert result.tool_calls[0]["name"] == "buscar_leads"
        assert result.tool_calls[0]["arguments"] == {"produto": "Link Tree"}
        assert result.tool_calls[0]["raw"] == '{"produto": "Link Tree"}'

    def test_sends_tools_to_configured_base_url(self):
        client, http = _client(_resposta({"content": "ok"}))
        tools = [{"type": "function", "function": {"name": "x", "parameters": {}}}]
        asyncio.run(
            client.chat(
                feature="assistente",
                messages=[{"role": "user", "content": "oi"}],
                api_key="teste",
                base_url="https://openrouter.ai/api/v1",
                extra_payload={"tools": tools, "tool_choice": "auto"},
            )
        )
        chamada = http.calls[0]
        assert chamada["url"] == "https://openrouter.ai/api/v1/chat/completions"
        assert chamada["headers"]["Authorization"] == "Bearer teste"
        assert chamada["json"]["tools"] == tools
        assert chamada["json"]["tool_choice"] == "auto"

    def test_broken_arguments_become_empty_dict(self):
        client, _ = _client(
            _resposta(
                {
                    "content": "",
                    "tool_calls": [
                        {"id": "c1", "function": {"name": "t", "arguments": "{nao é json"}}
                    ],
                }
            )
        )
        result = asyncio.run(
            client.chat(
                feature="assistente",
                messages=[{"role": "user", "content": "oi"}],
                api_key="teste",
                base_url="https://ia.exemplo/v1",
            )
        )
        assert result.tool_calls[0]["arguments"] == {}

    def test_plain_content_call_keeps_working(self, monkeypatch):
        """Regressão: copiloto e classificação nunca recebem tool_calls."""
        from app.config import settings

        monkeypatch.setattr(settings, "openrouter_api_key", "chave-de-teste")
        client, _ = _client(_resposta({"content": "resposta simples"}))
        result = asyncio.run(
            client.chat(
                feature="copiloto",
                messages=[{"role": "user", "content": "oi"}],
            )
        )
        assert result.content == "resposta simples"
        assert result.tool_calls is None
        assert result.tokens_in == 100
        assert result.tokens_out == 20
