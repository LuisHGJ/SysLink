"""Repository dos chunks indexados — a camada que "conversa" com o índice.

Duas buscas convivem aqui, cada uma com a sua força:

- **vetorial**: achar chunk cujo SIGNIFICADO se aproxima da consulta
  ("tá caro demais" ≈ "achei salgado o valor"). Feita no Postgres com
  `embedding <=> query` (distância de cosseno, candidato via índice HNSW).
- **lexical**: achar chunk que cita o TERMO exato ("Iron Fitness",
  "@ironfitness"). FTS com stemming em português no Postgres; ILIKE nos
  demais bancos.

Nenhuma das duas basta sozinha: a vetorial erra nome própria e número, a
lexical erra sinônimo e paráfrase. Quem junta as duas é o `RagService`
(fusão RRF), não este repository — aqui cada busca é crua e devolve score
próprio.

TODA query é filtrada por `user_id`. O `lead_id` é filtro opcional.
"""
import re

from sqlalchemy import func, text
from sqlalchemy.orm import Session

from app.models.lead_chunk_model import LeadChunk, is_vector_available
from app.services.embedding_service import cosine_similarity

# Quantos chunks o fallback em Python examina por busca vetorial.
_PYTHON_SCAN_LIMIT = 2000


class LeadChunkRepository:
    def __init__(self, db: Session, user_id: int):
        self.db = db
        self.user_id = user_id

    @property
    def _is_postgres(self) -> bool:
        return self.db.get_bind().dialect.name == "postgresql"

    def _scoped(self):
        return self.db.query(LeadChunk).filter(LeadChunk.user_id == self.user_id)

    # ── Escrita / indexação ─────────────────────────────────────────
    def by_lead(self, lead_id: int) -> list[LeadChunk]:
        return (
            self._scoped()
            .filter(LeadChunk.lead_id == lead_id)
            .order_by(LeadChunk.id.asc())
            .all()
        )

    def ficha(self, lead_id: int) -> LeadChunk | None:
        """O chunk "ficha" do lead (dados estruturados da tabela de leads)."""
        return (
            self._scoped()
            .filter(LeadChunk.lead_id == lead_id, LeadChunk.source == "ficha")
            .order_by(LeadChunk.id.asc())
            .first()
        )

    def replace_lead_chunks(self, lead_id: int, chunks: list[dict]) -> int:
        """Sincroniza os chunks do lead com a lista desejada.

        Diff por `content_hash`:
        - hash que sumiu do documento → linha apagada;
        - hash novo → inserido (embedding pode vir None);
        - hash já existente → só preenche o embedding se ele estava nulo.

        É isso que torna reindexar barato e idempotente: conversa que só
        cresceu não re-embeda os blocos antigos.
        """
        existentes = {c.content_hash: c for c in self.by_lead(lead_id)}
        desejados = {c["content_hash"] for c in chunks}
        removidos = 0

        for content_hash, chunk in existentes.items():
            if content_hash not in desejados:
                self.db.delete(chunk)
                removidos += 1

        gravados = 0
        for item in chunks:
            atual = existentes.get(item["content_hash"])
            if atual is None:
                self.db.add(
                    LeadChunk(
                        user_id=self.user_id,
                        lead_id=lead_id,
                        source=item["source"],
                        content=item["content"],
                        content_hash=item["content_hash"],
                        embedding=item.get("embedding"),
                    )
                )
                gravados += 1
            elif atual.embedding is None and item.get("embedding") is not None:
                atual.embedding = item["embedding"]
                gravados += 1

        # Reply que não mudou nada não abre transação: em base em dia o
        # caminho comum é justamente "diff vazio".
        if not gravados and not removidos:
            return 0

        self.db.commit()
        return gravados + removidos

    def missing_embeddings(self, lead_id: int) -> list[LeadChunk]:
        """Chunks do lead que ainda não têm vetor (precisam ser embedados)."""
        return (
            self._scoped()
            .filter(LeadChunk.lead_id == lead_id, LeadChunk.embedding.is_(None))
            .all()
        )

    def set_embedding(self, chunk: LeadChunk, vetor: list[float]) -> None:
        chunk.embedding = vetor
        self.db.commit()

    def delete_by_lead(self, lead_id: int) -> int:
        """Remove o índice de um lead (chamado ao apagar o lead)."""
        total = (
            self.db.query(LeadChunk)
            .filter(LeadChunk.lead_id == lead_id, LeadChunk.user_id == self.user_id)
            .delete(synchronize_session=False)
        )
        self.db.commit()
        return total

    def count(self) -> int:
        return self._scoped().count()

    # ── Busca vetorial ──────────────────────────────────────────────
    def vector_search(
        self,
        vetor: list[float],
        limit: int,
        lead_id: int | None = None,
        exclude_lead_id: int | None = None,
    ) -> list[dict]:
        """Chunks mais próximos do vetor, por similaridade de cosseno.

        Devolve `score` já normalizado para 0..1 (cosseno pode ser negativo;
        rankeamento só precisa da ordem, mas o endpoint mostra o número).
        """
        if self._is_postgres and is_vector_available():
            return self._vector_search_sql(vetor, limit, lead_id, exclude_lead_id)
        return self._vector_search_python(vetor, limit, lead_id, exclude_lead_id)

    def _vector_search_sql(
        self,
        vetor: list[float],
        limit: int,
        lead_id: int | None,
        exclude_lead_id: int | None,
    ) -> list[dict]:
        # `<=>` é o operador de distância de cosseno do pgvector:
        # 0 = vetores idênticos, 2 = opostos. Similaridade = 1 - distância.
        # O CAST de texto para vector mantém o bind como string simples
        # (evita depender do adaptador do psycopg2).
        literal = "[" + ",".join(f"{valor:.6f}" for valor in vetor) + "]"
        sql = text(
            """
            SELECT id, lead_id, source, content,
                   1 - (embedding <=> CAST(:vec AS vector)) AS score
            FROM lead_chunks
            WHERE user_id = :uid
              AND embedding IS NOT NULL
              AND (:lead_id IS NULL OR lead_id = :lead_id)
              AND (:exclude_lead_id IS NULL OR lead_id IS DISTINCT FROM :exclude_lead_id)
            ORDER BY embedding <=> CAST(:vec AS vector)
            LIMIT :limit
            """
        )
        rows = self.db.execute(
            sql,
            {
                "vec": literal,
                "uid": self.user_id,
                "lead_id": lead_id,
                "exclude_lead_id": exclude_lead_id,
                "limit": limit,
            },
        ).all()
        return [
            {
                "chunk": _row_to_dict(row),
                "score": float(row.score or 0.0),
            }
            for row in rows
        ]

    def _vector_search_python(
        self,
        vetor: list[float],
        limit: int,
        lead_id: int | None,
        exclude_lead_id: int | None,
    ) -> list[dict]:
        """Fallback: cosseno em Python sobre os chunks do usuário.

        Só roda em SQLite/teste ou Postgres sem pgvector. Caro por natureza
        (O(n) em memória), por isso o teto de linhas.
        """
        query = self._scoped().filter(LeadChunk.embedding.isnot(None))
        if lead_id is not None:
            query = query.filter(LeadChunk.lead_id == lead_id)
        if exclude_lead_id is not None:
            query = query.filter(
                (LeadChunk.lead_id.is_(None))
                | (LeadChunk.lead_id != exclude_lead_id)
            )
        candidatos = query.limit(_PYTHON_SCAN_LIMIT).all()

        pontuados = [
            {
                "chunk": {
                    "id": c.id,
                    "lead_id": c.lead_id,
                    "source": c.source,
                    "content": c.content,
                },
                "score": cosine_similarity(vetor, c.embedding or []),
            }
            for c in candidatos
        ]
        pontuados.sort(key=lambda item: item["score"], reverse=True)
        return pontuados[:limit]

    # ── Busca lexical ───────────────────────────────────────────────
    def lexical_search(
        self,
        consulta: str,
        limit: int,
        lead_id: int | None = None,
        exclude_lead_id: int | None = None,
    ) -> list[dict]:
        """Chunks que citam os termos da consulta (termo exato / FTS)."""
        termos = _terms(consulta)
        if not termos:
            return []

        if self._is_postgres:
            achados = self._lexical_search_fts(
                termos, limit, lead_id, exclude_lead_id
            )
            if achados:
                return achados
        return self._lexical_search_ilike(
            termos, limit, lead_id, exclude_lead_id
        )

    def _lexical_search_fts(
        self,
        termos: list[str],
        limit: int,
        lead_id: int | None,
        exclude_lead_id: int | None,
    ) -> list[dict]:
        """FTS do Postgres: stemming em português + `ts_rank` como score.

        A tsquery é montada com OR (`a | b | c`): `plainto_tsquery` juntaria
        tudo com AND e uma frase inteira raramente casaria. Cada palavra é
        sanitizada para não virar operador de tsquery.
        """
        tsquery = " | ".join(f"'{termo}'" for termo in termos)
        sql = text(
            """
            SELECT id, lead_id, source, content,
                   ts_rank(
                       to_tsvector('portuguese', content),
                       to_tsquery('portuguese', :q)
                   ) AS score
            FROM lead_chunks
            WHERE user_id = :uid
              AND to_tsvector('portuguese', content)
                  @@ to_tsquery('portuguese', :q)
              AND (:lead_id IS NULL OR lead_id = :lead_id)
              AND (:exclude_lead_id IS NULL OR lead_id IS DISTINCT FROM :exclude_lead_id)
            ORDER BY score DESC
            LIMIT :limit
            """
        )
        try:
            rows = self.db.execute(
                sql,
                {
                    "q": tsquery,
                    "uid": self.user_id,
                    "lead_id": lead_id,
                    "exclude_lead_id": exclude_lead_id,
                    "limit": limit,
                },
            ).all()
        except Exception:  # noqa: BLE001 — FTS é otimização, não requisito
            return []
        return [
            {"chunk": _row_to_dict(row), "score": float(row.score or 0.0)}
            for row in rows
        ]

    def _lexical_search_ilike(
        self,
        termos: list[str],
        limit: int,
        lead_id: int | None,
        exclude_lead_id: int | None,
    ) -> list[dict]:
        """Fallback portável: ILIKE por palavra + score = palavras casadas."""
        from sqlalchemy import or_

        query = self._scoped().filter(
            or_(*[LeadChunk.content.ilike(f"%{termo}%") for termo in termos])
        )
        if lead_id is not None:
            query = query.filter(LeadChunk.lead_id == lead_id)
        if exclude_lead_id is not None:
            query = query.filter(
                (LeadChunk.lead_id.is_(None))
                | (LeadChunk.lead_id != exclude_lead_id)
            )
        candidatos = query.limit(limit * 4).all()

        pontuados = []
        for chunk in candidatos:
            texto = chunk.content.lower()
            casados = sum(1 for termo in termos if termo in texto)
            pontuados.append(
                {
                    "chunk": {
                        "id": chunk.id,
                        "lead_id": chunk.lead_id,
                        "source": chunk.source,
                        "content": chunk.content,
                    },
                    "score": casados / len(termos),
                }
            )
        pontuados.sort(key=lambda item: item["score"], reverse=True)
        return pontuados[:limit]


def _row_to_dict(row) -> dict:
    return {
        "id": row.id,
        "lead_id": row.lead_id,
        "source": row.source,
        "content": row.content,
    }


_STOPWORDS = {
    "a", "o", "as", "os", "de", "da", "do", "das", "dos", "e", "é", "em",
    "um", "uma", "que", "para", "pra", "com", "no", "na", "nos", "nas", "por",
    "se", "ao", "à", "me", "te", "ele", "ela", "isso", "esse", "essa", "mas",
    "como", "mais", "muito", "já", "não", "sim", "the", "of", "and", "to",
}


def _terms(consulta: str) -> list[str]:
    """Palavras úteis da consulta (sem stopwords, minúsculas, sem símbolos)."""
    brutas = re.findall(r"[\w@#]+", consulta.lower())
    termos = [t for t in brutas if len(t) >= 3 and t not in _STOPWORDS]
    # Preserva ordem e remove repetição.
    return list(dict.fromkeys(termos))[:12]
