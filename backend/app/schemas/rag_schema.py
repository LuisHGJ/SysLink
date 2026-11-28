"""Schemas da busca semântica sobre a base de leads (RAG)."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class SearchRequest(BaseModel):
    """Consulta do vendedor sobre a própria base de leads."""
    model_config = ConfigDict(extra="forbid")

    query: str = Field(..., min_length=2, max_length=1000)
    # Quantos trechos devolver.
    k: int = Field(5, ge=1, le=20)
    # Restringe a busca a um lead (None = base inteira do usuário).
    lead_id: int | None = Field(None, ge=1)


class SearchResult(BaseModel):
    """Um trecho recuperado, com os scores que o colocaram ali."""
    lead_id: int | None = None
    nome: str | None = None
    source: str
    content: str
    # score fundido (RRF) e os parciais de cada busca — didático e debugável.
    score: float
    score_vetorial: float
    score_lexical: float


class SearchResponse(BaseModel):
    query: str
    # "hibrido" = vetor + lexical; "lexical" = sem provedor de embedding.
    modo: Literal["hibrido", "lexical"]
    results: list[SearchResult]


class ReindexResponse(BaseModel):
    leads: int
    chunks_alterados: int
    embeddings: int
