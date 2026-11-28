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
import httpx

from app.config import settings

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
    ):
        self.api_key = api_key if api_key is not None else settings.embedding_api_key
        self.base_url = (
            base_url if base_url is not None else settings.embedding_base_url
        ).rstrip("/")
        self.model = model if model is not None else settings.embedding_model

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
        """POST no provedor — isolado para os testes (monkeypatch)."""
        try:
            async with httpx.AsyncClient(
                timeout=settings.embedding_timeout_seconds
            ) as cliente:
                resposta = await cliente.post(
                    f"{self.base_url}/embeddings",
                    headers={
                        "Authorization": f"Bearer {self.api_key}",
                        "Content-Type": "application/json",
                    },
                    json=self._payload(texts),
                )
        except httpx.HTTPError as exc:
            raise EmbeddingUnavailable(f"falha de rede: {exc}") from None

        if resposta.status_code != 200:
            raise EmbeddingUnavailable(
                f"provedor respondeu {resposta.status_code}"
            )

        dados = resposta.json().get("data") or []
        # Alguns provedores devolvem fora de ordem — reordena por `index`.
        dados = sorted(dados, key=lambda item: item.get("index", 0))
        vetores = [item["embedding"] for item in dados]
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
