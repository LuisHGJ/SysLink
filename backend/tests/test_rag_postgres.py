"""Testes de INTEGRAÇÃO do caminho pgvector (Postgres real).

O RAG tem dois caminhos de banco, e a suíte normal (SQLite em memória) só
exercita um deles:

- **teste/SQLite** — vetor serializado em JSON + cosseno em Python;
- **Postgres** — coluna `vector(N)` nativa, operador de distância `<=>`,
  índice HNSW, FTS em português com `ts_rank`.

Este módulo cobre o segundo em um Postgres de verdade, substituindo a
verificação manual que antes era feita com script avulso: tipo da coluna,
extensão instalada, índices criados no startup, ordenação por cosseno e
busca lexical por stemming.

Como rodar (serviço `db_test` descartável, dados em tmpfs):

    docker compose --profile test up -d db_test
    cd backend && python -m pytest -q tests/test_rag_postgres.py

Ou aponte para qualquer Postgres com pgvector:

    RAG_TEST_DATABASE_URL=postgresql+psycopg2://user:senha@host:5432/postgres \
        python -m pytest -q tests/test_rag_postgres.py

Sem servidor acessível (ou sem a extensão disponível) os testes são
PULADOS com a razão — a suíte principal continua verde sem Docker.
"""
import hashlib
import os

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from app.config import settings
from app.database import Base
from app.models.lead_chunk_model import (
    LeadChunk,
    is_vector_available,
    set_vector_available,
)
from app.models.lead_model import Lead
from app.models.user_model import User
from app.repositories.lead_chunk_repository import LeadChunkRepository

# Banco descartável criado e removido pelos próprios testes: o Postgres de
# teste é usado como servidor, nunca como base de dados da aplicação.
_TEST_DATABASE_URL = os.getenv(
    "RAG_TEST_DATABASE_URL",
    "postgresql+psycopg2://postgres:postgres@127.0.0.1:55433/postgres",
)
_SCRATCH_DB = "syslink_rag_it"

# Dimensão mínima: com 3 eixos os vetores do teste ficam legíveis e o DDL
# prova que o tipo é `vector(N)` — o N real vem de settings.
_TEST_DIMENSIONS = 3


@pytest.fixture(scope="module")
def pg_engine():
    """Postgres real com pgvector, num banco descartável (`syslink_rag_it`)."""
    url = make_url(_TEST_DATABASE_URL)
    try:
        admin = create_engine(
            _TEST_DATABASE_URL, isolation_level="AUTOCOMMIT", poolclass=NullPool
        )
        with admin.connect() as conn:
            tem_vector = conn.execute(
                text("SELECT 1 FROM pg_available_extensions WHERE name = 'vector'")
            ).first()
            if not tem_vector:
                pytest.skip("Postgres de teste sem a extensão pgvector disponível")
            conn.execute(
                text(f'DROP DATABASE IF EXISTS "{_SCRATCH_DB}" WITH (FORCE)')
            )
            conn.execute(text(f'CREATE DATABASE "{_SCRATCH_DB}"'))
    except Exception as exc:  # noqa: BLE001 — ausência de servidor é skip, não falha
        pytest.skip(
            f"Postgres de teste indisponível em {url.host}:{url.port}: {exc}"
        )

    engine = create_engine(url.set(database=_SCRATCH_DB), poolclass=NullPool)
    # `settings.embedding_dimensions` define o N do `vector(N)` no DDL.
    monkey = pytest.MonkeyPatch()
    monkey.setattr(settings, "embedding_dimensions", _TEST_DIMENSIONS)
    with engine.begin() as conn:
        conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
    set_vector_available(True)
    try:
        # Só as tabelas que o RAG toca (users/leads pela FK, lead_chunks).
        Base.metadata.create_all(
            engine,
            tables=[User.__table__, Lead.__table__, LeadChunk.__table__],
        )
        yield engine
    finally:
        set_vector_available(False)
        monkey.undo()
        engine.dispose()
        try:
            with admin.connect() as conn:
                conn.execute(
                    text(f'DROP DATABASE IF EXISTS "{_SCRATCH_DB}" WITH (FORCE)')
                )
        finally:
            admin.dispose()


@pytest.fixture()
def db(pg_engine):
    session = sessionmaker(bind=pg_engine, autoflush=False)()
    try:
        yield session
    finally:
        session.rollback()
        session.close()


# ── Dados auxiliares ────────────────────────────────────────────────
def _user(db, email: str) -> User:
    user = User(email=email, password_hash="x", email_verified=True)
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def _lead(db, user: User, nome: str) -> Lead:
    lead = Lead(
        user_id=user.id,
        nome=nome,
        produto="Sistema",
        dificuldade="Médio",
    )
    db.add(lead)
    db.commit()
    db.refresh(lead)
    return lead


def _chunk(db, user, lead, content: str, embedding, source="ficha") -> LeadChunk:
    chunk = LeadChunk(
        user_id=user.id,
        lead_id=lead.id,
        source=source,
        content=content,
        content_hash=hashlib.sha256(content.encode()).hexdigest(),
        embedding=embedding,
    )
    db.add(chunk)
    db.commit()
    db.refresh(chunk)
    return chunk


def _must_not_fall_back(monkeypatch, nome: str) -> None:
    """Falha o teste se o caminho de fallback for usado (prova o SQL real)."""

    def _boom(*args, **kwargs):
        raise AssertionError(f"o fallback {nome} não deveria rodar no Postgres")

    monkeypatch.setattr(LeadChunkRepository, nome, _boom)


# ── Schema / startup ────────────────────────────────────────────────
def test_embedding_column_is_native_vector(pg_engine, db):
    """O TypeDecorator resolve para `vector(N)` nativo, não TEXT/JSON."""
    u = _user(db, "schema@pg.test")
    lead = _lead(db, u, "Lead Schema")
    chunk = _chunk(db, u, lead, "conteudo", [1.0, 0.0, 0.0])

    with pg_engine.connect() as conn:
        tipo = conn.execute(
            text(
                """
                SELECT format_type(a.atttypid, a.atttypmod)
                FROM pg_attribute a
                JOIN pg_class c ON c.oid = a.attrelid
                WHERE c.relname = 'lead_chunks'
                  AND a.attname = 'embedding'
                  AND a.attnum > 0
                  AND NOT a.attisdropped
                """
            )
        ).scalar_one()
        versao = conn.execute(
            text("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
        ).scalar_one()

    assert tipo == f"vector({_TEST_DIMENSIONS})"
    assert versao, "a extensão vector precisa estar instalada"
    # Ida e volta pelo ORM: list[float] entra e volta como list[float].
    assert chunk.embedding == [1.0, 0.0, 0.0]


def test_startup_creates_hnsw_and_fts_indexes(pg_engine, monkeypatch):
    """`_enable_pgvector` + `_ensure_rag_indexes` num Postgres de verdade.

    É o mesmo caminho que roda no `lifespan` da API: liga o suporte
    vetorial e cria o índice HNSW (cosseno) e o GIN de full-text.
    """
    import app.main as main

    monkeypatch.setattr(main, "engine", pg_engine)

    main._enable_pgvector()
    main._ensure_rag_indexes()

    assert is_vector_available() is True
    with pg_engine.connect() as conn:
        indices = dict(
            conn.execute(
                text(
                    "SELECT indexname, indexdef FROM pg_indexes "
                    "WHERE tablename = 'lead_chunks'"
                )
            ).all()
        )

    hnsw = indices["ix_lead_chunks_embedding_hnsw"].lower()
    assert "using hnsw" in hnsw
    assert "vector_cosine_ops" in hnsw
    assert "gin" in indices["ix_lead_chunks_content_fts"].lower()


# ── Busca vetorial (SQL) ────────────────────────────────────────────
def test_vector_search_orders_by_cosine_and_scopes_user(pg_engine, db, monkeypatch):
    """`<=>` ordena por cosseno, respeita user_id, lead_id e exclude_lead_id."""
    _must_not_fall_back(monkeypatch, "_vector_search_python")

    dono = _user(db, "vetor@pg.test")
    intruso = _user(db, "vetor-outro@pg.test")
    lead_a = _lead(db, dono, "Lead A")
    lead_b = _lead(db, dono, "Lead B")
    lead_alheio = _lead(db, intruso, "Lead Alheio")

    perto = _chunk(db, dono, lead_a, "achei o valor salgado", [1.0, 0.0, 0.0])
    longe = _chunk(db, dono, lead_a, "quero um site novo", [0.0, 1.0, 0.0])
    mesmo_assunto = _chunk(db, dono, lead_b, "também achei caro", [1.0, 0.0, 0.0])
    alheio = _chunk(db, intruso, lead_alheio, "achei caro", [1.0, 0.0, 0.0])

    repo = LeadChunkRepository(db, dono.id)
    consulta = [1.0, 0.0, 0.0]

    todos = repo.vector_search(consulta, limit=10)
    ids = [hit["chunk"]["id"] for hit in todos]
    assert alheio.id not in ids, "chunk de outro usuário nunca aparece"
    assert ids[0] == perto.id
    assert todos[0]["score"] == pytest.approx(1.0, abs=1e-6)
    assert ids[-1] == longe.id
    assert todos[-1]["score"] == pytest.approx(0.0, abs=1e-6)

    so_lead_a = repo.vector_search(consulta, limit=10, lead_id=lead_a.id)
    assert {hit["chunk"]["id"] for hit in so_lead_a} == {perto.id, longe.id}

    sem_lead_a = repo.vector_search(consulta, limit=10, exclude_lead_id=lead_a.id)
    assert [hit["chunk"]["id"] for hit in sem_lead_a] == [mesmo_assunto.id]


def test_vector_search_respects_limit(pg_engine, db):
    dono = _user(db, "limite@pg.test")
    lead = _lead(db, dono, "Lead Limite")
    for indice in range(4):
        _chunk(db, dono, lead, f"trecho {indice}", [1.0, indice / 10, 0.0])

    hits = LeadChunkRepository(db, dono.id).vector_search([1.0, 0.0, 0.0], limit=2)
    assert len(hits) == 2


# ── Busca lexical (FTS) ─────────────────────────────────────────────
def test_lexical_search_uses_fts_stemming(pg_engine, db, monkeypatch):
    """FTS com stemming em português: "sistema" acha "sistemas" (ILIKE não)."""
    _must_not_fall_back(monkeypatch, "_lexical_search_ilike")

    dono = _user(db, "fts@pg.test")
    lead = _lead(db, dono, "Lead FTS")
    alvo = _chunk(db, dono, lead, "Estou contratando um sistema novo", None)
    _chunk(db, dono, lead, "Conversa sobre prazo de entrega", None)

    hits = LeadChunkRepository(db, dono.id).lexical_search("sistema", limit=10)

    assert [hit["chunk"]["id"] for hit in hits] == [alvo.id]
    assert hits[0]["score"] > 0


def test_lexical_search_scopes_user(pg_engine, db):
    dono = _user(db, "fts-dono@pg.test")
    intruso = _user(db, "fts-intruso@pg.test")
    meu = _chunk(db, dono, _lead(db, dono, "Meu Lead"), "academia iron fitness", None)
    _chunk(db, intruso, _lead(db, intruso, "Lead Alheio"), "academia iron fitness", None)

    hits = LeadChunkRepository(db, dono.id).lexical_search("academia", limit=10)
    assert [hit["chunk"]["id"] for hit in hits] == [meu.id]
