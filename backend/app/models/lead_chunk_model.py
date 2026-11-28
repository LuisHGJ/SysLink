"""Chunk de conhecimento + embedding — a base do RAG sobre leads.

Um "chunk" é um pedaço de texto pequeno e autocontido (a ficha de um lead,
um bloco de conversa), guardado junto do seu vetor de embedding. Em vez de
injetar a ficha inteira no prompt, o copiloto busca os chunks mais
relevantes para a fala atual do cliente e monta o contexto com eles.

Por que uma tabela separada (e não uma coluna em `leads`)?
- Um lead gera VÁRIOS chunks (ficha + N blocos de conversa), cada um com
  seu próprio vetor: a busca trabalha no grão do trecho, não do registro;
- reconstruir o índice não mexe na tabela de leads (nem no CRM).

Portabilidade (o projeto roda Postgres em produção e SQLite nos testes):
- Postgres + extensão `vector` disponível → coluna real `vector(1536)`,
  com busca por distância de cosseno feita pelo banco (índice HNSW);
- qualquer outro caso (SQLite, Postgres sem a extensão) → coluna TEXT com
  o vetor serializado em JSON e cosseno calculado em Python. A busca
  lexical continua funcionando; só a parte vetorial degrada.
"""
import json
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import TypeDecorator

from app.config import settings
from app.database import Base

try:  # pgvector só é necessário no Postgres; sem ele o app degrada p/ lexical.
    from pgvector.sqlalchemy import Vector
except ImportError:  # pragma: no cover - ambiente sem a dependência
    Vector = None


# ── Estado do suporte vetorial (ligado no startup, ver app/main.py) ──
# `CREATE EXTENSION vector` pode falhar (imagem do Postgres sem pgvector,
# usuário sem permissão). Nesse caso seguimos sem busca vetorial em vez de
# derrubar a aplicação: a busca híbrida vira lexical.
_vector_available = False


def set_vector_available(flag: bool) -> None:
    """Marca se o Postgres atual tem a extensão `vector` pronta para uso."""
    global _vector_available
    _vector_available = bool(flag)


def is_vector_available() -> bool:
    return _vector_available


class Embedding(TypeDecorator):
    """Coluna de vetor que se adapta ao dialeto.

    `load_dialect_impl` decide o tipo REAL da coluna no DDL:
    - Postgres com pgvector → `vector(<dim>)` (tipo nativo, indexável);
    - resto → `TEXT` com `[0.1, 0.2, ...]` em JSON.

    No caminho Postgres devolvemos a lista como está: o tipo `Vector` do
    pgvector registra o adaptador que serializa `list[float]` para o
    formato `[1,2,3]` que o Postgres entende.
    """

    impl = Text
    cache_ok = True

    def load_dialect_impl(self, dialect):
        if dialect.name == "postgresql" and _vector_available and Vector is not None:
            return dialect.type_descriptor(Vector(settings.embedding_dimensions))
        return dialect.type_descriptor(Text())

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        if dialect.name == "postgresql" and _vector_available:
            return value
        return json.dumps(list(value))

    def process_result_value(self, value, dialect):
        if value is None or isinstance(value, list):
            return value
        if isinstance(value, str):
            try:
                return json.loads(value)
            except ValueError:  # pragma: no cover - vetor corrompido
                return None
        return list(value)


class LeadChunk(Base):
    """Trecho indexado de um lead (ficha ou conversa) com seu embedding."""

    __tablename__ = "lead_chunks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    # Dono do chunk — toda busca é filtrada por ele (mesmo escopo do CRM).
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id"), nullable=False, index=True
    )
    # Lead de origem. Nullable para permitir, no futuro, chunks de material
    # de vendas (script/produto) na mesma tabela.
    lead_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("leads.id"), nullable=True, index=True
    )
    # "ficha" (dados estruturados) | "conversa" (bloco de mensagens)
    source: Mapped[str] = mapped_column(String(20), nullable=False, default="ficha")
    content: Mapped[str] = mapped_column(Text, nullable=False)
    # sha256 do conteúdo: reindexar só re-embeda o que mudou de fato.
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    # NULL quando o texto foi indexado sem provedor de embedding — o chunk
    # continua achável pela busca lexical, só não entra na busca vetorial.
    embedding: Mapped[list | None] = mapped_column(Embedding(), nullable=True)
    criado_em: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now()
    )
