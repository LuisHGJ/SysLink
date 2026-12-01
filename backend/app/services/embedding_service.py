"""Cliente de embeddings — texto → vetor.

Fala com qualquer API compatível com `POST /embeddings` do OpenAI
(OpenAI, Together, Voyage via gateway, Ollama, etc.), configurável por
`EMBEDDING_BASE_URL` / `EMBEDDING_MODEL` / `EMBEDDING_DIMENSIONS`.

Regra de ouro do módulo: **embedding é melhor-esforço**. Sem chave, sem
rede ou com o provedor fora do ar, `embed()` levanta `EmbeddingUnavailable`
e quem chamou cai para a busca lexical — o copiloto nunca deixa de
responder por causa do RAG.

A chamada HTTP fica isolada em `_embed()` para os testes substituírem sem
rede (mesmo padrão de `MessageService._chat` e `_offline_tavily`).
"""
from app.config import settings
from app.services.llm_client import LLMClient, LLMError

# Um lote por vez: 96 textos cabem no limite de tokens da maioria dos
# modelos e evitam payload gigante.
EMBEDDING_BATCH_SIZE = 96


class EmbeddingUnavailable(Exception):
    """Provedor de embeddings indisponível (sem chave, rede ou erro HTTP)."""


class EmbeddingService:
    def __init__(
        self,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
        recorder=None,
    ):
        self.api_key = api_key if api_key is not None else settings.embedding_api_key
        self.base_url = (
            base_url if base_url is not None else settings.embedding_base_url
        ).rstrip("/")
        self.model = model if model is not None else settings.embedding_model
        # `AiCallRepository` opcional — liga a telemetria de tokens/custo
        # das chamadas de embedding no painel de LLMOps.
        self.recorder = recorder

    @property
    def enabled(self) -> bool:
        """Sem chave configurada não há como gerar vetor (busca só lexical)."""
        return bool(self.api_key and self.base_url and self.model)

    async def embed(self, texts: list[str]) -> list[list[float]]:
        """Vetores na mesma ordem dos textos (em lotes, se necessário)."""
        if not texts:
            return []
        if not self.enabled:
            raise EmbeddingUnavailable("embedding_api_key não configurada")

        vetores: list[list[float]] = []
        for inicio in range(0, len(texts), EMBEDDING_BATCH_SIZE):
            lote = texts[inicio : inicio + EMBEDDING_BATCH_SIZE]
            vetores.extend(await self._embed(lote))
        return vetores

    def _payload(self, texts: list[str]) -> dict:
        """Corpo do POST. `dimensions` pede truncagem (Matryoshka) ao provedor.

        Necessário para modelos nativos de 2048/4096 dims: o HNSW do
        pgvector aceita no máximo 2000 no tipo `vector`, e o vetor precisa
        ter exatamente a dimensão da coluna.
        """
        corpo = {"model": self.model, "input": texts}
        if settings.embedding_dimensions:
            corpo["dimensions"] = settings.embedding_dimensions
        return corpo

    async def _embed(self, texts: list[str]) -> list[list[float]]:
        """POST no provedor — isolado para os testes (monkeypatch).

        A chamada passa pelo `LLMClient` (medição de tokens/custo/latência);
        o corpo continua vindo de `_payload`, que é o que os testes cobrem.
        """
        try:
            resultado = await LLMClient(self.recorder).embed(
                texts=texts,
                body=self._payload(texts),
                api_key=self.api_key,
                base_url=self.base_url,
                model=self.model,
                timeout=settings.embedding_timeout_seconds,
            )
        except LLMError as exc:
            raise EmbeddingUnavailable(exc.detail or str(exc)) from None

        vetores = resultado.vectors or []
        if len(vetores) != len(texts):
            raise EmbeddingUnavailable("resposta com quantidade de vetores errada")
        return vetores


def cosine_similarity(a: list[float], b: list[float]) -> float:
    """Similaridade de cosseno (-1..1) — usada no fallback em Python.

    O Postgres calcula isso no índice (`<=>`); aqui só existe para o
    ambiente de teste/SQLite e para bancos sem pgvector.
    """
    if not a or not b or len(a) != len(b):
        return 0.0
    ponto = sum(x * y for x, y in zip(a, b))
    norma_a = sum(x * x for x in a) ** 0.5
    norma_b = sum(y * y for y in b) ** 0.5
    if norma_a == 0 or norma_b == 0:
        return 0.0
    return ponto / (norma_a * norma_b)
