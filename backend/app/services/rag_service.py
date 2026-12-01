"""RAG sobre a base de leads — indexação, recuperação e montagem de contexto.

O fluxo completo, em ordem:

1. **chunking** — a ficha de um lead e o histórico de conversa são
   cortados em trechos pequenos e autocontidos (`_chunks_for_lead`);
2. **indexação incremental** — cada trecho tem um `content_hash`; só o
   que mudou é re-embedado (`sync_lead`);
3. **retrieval híbrido** — a fala atual do cliente vira uma consulta que
   roda em DUAS buscas independentes (vetorial + lexical) e é fundida por
   Reciprocal Rank Fusion (`retrieve`);
4. **contexto** — os trechos recuperados viram o bloco do system prompt
   (`build_context_block`).

Por que híbrido e não só vetor: embedding é bom em significado e ruim em
literal (nome, @, número). Busca lexical é o contrário. RRF resolve sem
precisar calibrar escalas — cada busca contribui com `1/(60+rank)`, então
o que aparece nas duas listas sobe naturalmente.

Se não houver provedor de embedding, tudo continua: vetorial devolve
vazio, lexical sustenta a busca. É degradação gradual, não falha.
"""
import hashlib
import re

from sqlalchemy.orm import Session

from app.exceptions import NotFoundError
from app.logging_config import get_logger
from app.repositories.ai_call_repository import AiCallRepository
from app.repositories.lead_chunk_repository import LeadChunkRepository
from app.repositories.lead_repository import LeadRepository
from app.repositories.message_repository import MessageRepository
from app.services.embedding_service import EmbeddingService, EmbeddingUnavailable

logger = get_logger(__name__)

# Constante clássica do RRF (Cormack et al., 2009). 60 achata a diferença
# entre as primeiras posições sem deixar o topo empatar.
RRF_K = 60

# Bloco de conversa: no máximo 6 mensagens ou ~700 caracteres. Trecho
# pequeno = embedding mais específico; grande demais dilui o assunto.
_CHUNK_MAX_MESSAGES = 6
_CHUNK_MAX_CHARS = 700

# Cabeçalho do bloco no system prompt (contrato com o prompt de vendas).
FICHA_HEADER = "\n\n## DADOS DO LEAD (com quem você vai falar)\n\n"
CASOS_HEADER = "\n\n## CASOS SEMELHANTES DA BASE (contexto recuperado)\n\n"
_NO_INVENT = (
    "NÃO invente dados sobre o lead que não estejam aqui."
)


def _hash(texto: str) -> str:
    return hashlib.sha256(texto.strip().encode("utf-8")).hexdigest()


def _normalize(texto: str) -> str:
    """Colapsa espaços/quebras — evita hash diferente por formatação."""
    return re.sub(r"\s+", " ", texto).strip()


def ficha_text(lead) -> str:
    """A ficha como texto indexável (mesmos campos do bloco do prompt)."""
    linhas = [
        f"- Nome: {lead.nome}",
        f"- Empresa: {lead.empresa or 'não informada'}",
        f"- Instagram: {lead.instagram or 'não informado'}",
        f"- Contato: {lead.contato or 'não informado'}",
        f"- Produto que ele precisa: {lead.produto}",
        f"- Dificuldade estimada: {lead.dificuldade}",
        f"- Status no CRM: {lead.status}",
        f"- Último contato: {lead.ultimo_contato or 'nenhum'}",
    ]
    return "\n".join(linhas)


class RagService:
    """Indexa e recupera conhecimento da base de leads do usuário."""

    def __init__(
        self,
        db: Session,
        user_id: int,
        embedder: EmbeddingService | None = None,
        lead_repo: LeadRepository | None = None,
        message_repo: MessageRepository | None = None,
        chunk_repo: LeadChunkRepository | None = None,
    ):
        self.db = db
        self.user_id = user_id
        # O embedder recebe a telemetria já escopada por usuário: cada
        # lote de embedding vira uma linha em `ai_calls`.
        self.embedder = embedder or EmbeddingService(
            recorder=AiCallRepository(db, user_id)
        )
        self.lead_repo = lead_repo or LeadRepository(db, user_id)
        self.message_repo = message_repo or MessageRepository(db, user_id)
        self.chunk_repo = chunk_repo or LeadChunkRepository(db, user_id)

    # ── Chunking ────────────────────────────────────────────────────
    def _chunks_for_lead(self, lead, mensagens) -> list[dict]:
        """Documento do lead fatiado em trechos (ficha + blocos de conversa)."""
        chunks: list[dict] = [
            {
                "source": "ficha",
                "content": ficha_text(lead),
            }
        ]

        bloco: list[str] = []
        for msg in mensagens:
            papel = "Cliente" if msg.autor == "cliente" else "Vendedor"
            bloco.append(f"{papel}: {_normalize(msg.texto)}")
            tamanho = sum(len(linha) for linha in bloco)
            if len(bloco) >= _CHUNK_MAX_MESSAGES or tamanho >= _CHUNK_MAX_CHARS:
                chunks.append(
                    {
                        "source": "conversa",
                        "content": f"Conversa com {lead.nome}:\n" + "\n".join(bloco),
                    }
                )
                bloco = []
        if bloco:
            chunks.append(
                {
                    "source": "conversa",
                    "content": f"Conversa com {lead.nome}:\n" + "\n".join(bloco),
                }
            )

        for chunk in chunks:
            chunk["content_hash"] = _hash(chunk["content"])
        return chunks

    # ── Indexação ───────────────────────────────────────────────────
    async def _embed_many(self, textos: list[str]) -> list[list[float] | None]:
        """Vetores (ou None) sem nunca estourar para o chamador."""
        try:
            return await self.embedder.embed(textos)
        except EmbeddingUnavailable as exc:
            logger.warning("rag_embedding_unavailable", error=str(exc))
            return [None] * len(textos)

    async def sync_lead(self, lead, force_embed: bool = False) -> dict:
        """Sincroniza o índice de UM lead com o estado atual do banco.

        Idempotente por hash. Devolve contagem do que mudou — útil no log e
        para o endpoint de reindexação.
        """
        mensagens = self.message_repo.by_lead(lead.id)
        desejados = self._chunks_for_lead(lead, mensagens)
        novos = self.chunk_repo.replace_lead_chunks(lead.id, desejados)

        # Embeda o que ainda está sem vetor (inclusive chunks que acabaram
        # de entrar). Falha do provedor deixa embedding NULL — a busca
        # lexical acha o chunk de qualquer jeito.
        pendentes = self.chunk_repo.missing_embeddings(lead.id)
        embedados = 0
        if pendentes:
            vetores = await self._embed_many([c.content for c in pendentes])
            for chunk, vetor in zip(pendentes, vetores):
                if vetor is None:
                    continue
                self.chunk_repo.set_embedding(chunk, vetor)
                embedados += 1

        return {"chunks_alterados": novos, "embeddings": embedados}

    async def reindex_lead(self, lead_id: int) -> dict:
        """Reconstrói o índice de um lead do zero."""
        lead = self.lead_repo.get_by_id(lead_id)
        if lead is None:
            raise NotFoundError("Lead não encontrado")
        self.chunk_repo.delete_by_lead(lead_id)
        return await self.sync_lead(lead)

    async def reindex_all(self) -> dict:
        """Backfill: indexa todos os leads do usuário (primeira carga)."""
        leads = self.lead_repo.list_all()
        total_chunks = 0
        total_embeddings = 0
        for lead in leads:
            resultado = await self.sync_lead(lead)
            total_chunks += resultado["chunks_alterados"]
            total_embeddings += resultado["embeddings"]
        logger.info(
            "rag_reindex_all",
            leads=len(leads),
            chunks=total_chunks,
            embeddings=total_embeddings,
        )
        return {
            "leads": len(leads),
            "chunks_alterados": total_chunks,
            "embeddings": total_embeddings,
        }

    # ── Retrieval ───────────────────────────────────────────────────
    async def retrieve(
        self,
        consulta: str,
        k: int = 5,
        lead_id: int | None = None,
        exclude_lead_id: int | None = None,
    ) -> list[dict]:
        """Top-k trechos relevantes, fundindo busca vetorial e lexical (RRF).

        `lead_id` restringe ao lead alvo; `exclude_lead_id` serve para
        "casos parecidos" (mesma base, sem repetir o próprio lead).
        """
        if not consulta or not consulta.strip():
            return []

        vetorial: list[dict] = []
        try:
            vetor = (await self.embedder.embed([consulta]))[0]
        except EmbeddingUnavailable as exc:
            logger.info("rag_query_embedding_skipped", reason=str(exc))
            vetor = None
        if vetor is not None:
            vetorial = self.chunk_repo.vector_search(
                vetor, limit=k * 2, lead_id=lead_id, exclude_lead_id=exclude_lead_id
            )

        lexical = self.chunk_repo.lexical_search(
            consulta, limit=k * 2, lead_id=lead_id, exclude_lead_id=exclude_lead_id
        )

        # Reciprocal Rank Fusion: cada lista vota com 1/(60 + posição).
        # Não exige normalizar os scores (cosseno ~0..1, ts_rank ~0..0.1).
        fundido: dict[int, dict] = {}
        for posicao, hit in enumerate(vetorial):
            chunk_id = hit["chunk"]["id"]
            fundido[chunk_id] = {
                "chunk": hit["chunk"],
                "score": 1 / (RRF_K + posicao + 1),
                "score_vetorial": hit["score"],
                "score_lexical": 0.0,
            }
        for posicao, hit in enumerate(lexical):
            chunk_id = hit["chunk"]["id"]
            entrada = fundido.setdefault(
                chunk_id,
                {
                    "chunk": hit["chunk"],
                    "score": 0.0,
                    "score_vetorial": 0.0,
                    "score_lexical": hit["score"],
                },
            )
            entrada["score"] += 1 / (RRF_K + posicao + 1)
            entrada["score_lexical"] = hit["score"]

        ordenados = sorted(fundido.values(), key=lambda item: item["score"], reverse=True)
        return ordenados[:k]

    # ── Parcial de busca para o endpoint ────────────────────────────
    async def search(
        self,
        consulta: str,
        k: int = 5,
        lead_id: int | None = None,
    ) -> dict:
        """Busca crua (endpoint /rag/search) com o nome do lead resolvido."""
        await self.ensure_base_indexed(lead_id=lead_id)
        hits = await self.retrieve(consulta, k=k, lead_id=lead_id)

        nomes = {
            lead.id: lead.nome for lead in self.lead_repo.list_all()
        }
        return {
            "query": consulta,
            "modo": "hibrido" if self.embedder.enabled else "lexical",
            "results": [
                {
                    "lead_id": hit["chunk"]["lead_id"],
                    "nome": nomes.get(hit["chunk"]["lead_id"]),
                    "source": hit["chunk"]["source"],
                    "content": hit["chunk"]["content"],
                    "score": round(hit["score"], 6),
                    "score_vetorial": round(hit["score_vetorial"], 6),
                    "score_lexical": round(hit["score_lexical"], 6),
                }
                for hit in hits
            ],
        }

    async def backfill_missing(self) -> dict:
        """Indexa SÓ os leads ainda sem nenhum chunk.

        Backfill preguiçoso da primeira carga: um EXISTS devolve apenas os
        leads que faltam, então rodar de novo com a base em dia não lê
        nenhum lead — ao contrário do `reindex_all`, que relê a base inteira.
        """
        faltantes = self.lead_repo.without_chunks()
        total_chunks = 0
        total_embeddings = 0
        for lead in faltantes:
            resultado = await self.sync_lead(lead)
            total_chunks += resultado["chunks_alterados"]
            total_embeddings += resultado["embeddings"]
        if faltantes:
            logger.info(
                "rag_backfill",
                leads=len(faltantes),
                chunks=total_chunks,
                embeddings=total_embeddings,
            )
        return {
            "leads": len(faltantes),
            "chunks_alterados": total_chunks,
            "embeddings": total_embeddings,
        }

    async def ensure_base_indexed(self, lead_id: int | None = None) -> None:
        """Prepara a busca: índice do alvo + backfill do que ainda faltar.

        O alvo é sincronizado de forma incremental (só o que mudou é
        re-embeddado) e o backfill só toca leads sem chunk: base já
        indexada custa uma query EXISTS que volta vazia.
        """
        if lead_id is not None:
            lead = self.lead_repo.get_by_id(lead_id)
            if lead is None:
                raise NotFoundError("Lead não encontrado")
            await self.sync_lead(lead)
        await self.backfill_missing()

    # ── Contexto do prompt ──────────────────────────────────────────
    async def build_context_block(self, lead, consulta: str, k: int = 3) -> str:
        """Bloco de contexto do copiloto montado por retrieval.

        Composição:
        - **ficha fixada**: o chunk "ficha" do lead alvo (consultado no
          índice pelo `lead_id`, não montado à mão) — é contexto obrigatório
          e barato; buscá-lo por similaridade só arriscaria perdê-lo;
        - **casos semelhantes**: top-k trechos de OUTROS leads do usuário,
          recuperados a partir da fala atual do cliente. É o que dá à IA
          exemplos reais de conversa (objeção já tratada, lead parecido).

        Sem índice e sem embedding ainda funciona: a ficha é indexada na
        hora (o `content` é gravado mesmo sem vetor).
        """
        # Alvo primeiro (contexto obrigatório) e depois só os leads que
        # ainda não têm chunk. O alvo é sincronizado SEMPRE, mas de forma
        # incremental: o diff por `content_hash` re-embeda apenas o bloco
        # de conversa que cresceu desde o último reply. É o que mantém o
        # índice acompanhando a conversa sem `POST /rag/reindex`.
        await self.sync_lead(lead)
        await self.backfill_missing()
        ficha = self.chunk_repo.ficha(lead.id)

        partes = [FICHA_HEADER]
        if ficha is not None:
            partes.append(ficha.content)
        else:
            # Caminho de emergência: banco não indexou (ex.: falha ao gravar).
            partes.append(ficha_text(lead))

        partes.append(
            "\n\nUse estes dados para personalizar a mensagem (trate pelo nome e "
            "ligue a solução ao produto indicado acima). " + _NO_INVENT
        )

        casos = await self.retrieve(consulta, k=k, exclude_lead_id=lead.id)
        if casos:
            blocos = [
                f"[{hit['chunk']['source']}] {_normalize(hit['chunk']['content'])}"
                for hit in casos
            ]
            partes.append(CASOS_HEADER + "\n\n".join(blocos))
            partes.append(
                "\n\nOs casos acima são de OUTROS leads. Use só como referência "
                "de padrão de conversa; não cite nome, empresa nem dado deles "
                "na mensagem para este lead."
            )

        return "".join(partes)
