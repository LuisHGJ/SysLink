<p align="center">
  <img src="logo.png" alt="SysLink" width="96" />
</p>

<h1 align="center">SysLink</h1>

<p align="center">
  <strong>CRM + gerador de páginas de link na bio, com LLMs, RAG e Agentes de IA</strong><br/>
  <sub>Harness Engineering · LLMOps · LangChain</sub>
</p>

<p align="center">
  <a href="#-aviso-importante">⚠️ Aviso</a> ·
  <a href="#-o-que-está-funcionando">O que funciona</a> ·
  <a href="#-o-que-falta">O que falta</a> ·
  <a href="#-roadmap-curto">Roadmap</a> ·
  <a href="#-como-rodar">Como rodar</a>
</p>

---

## ⚠️ Aviso importante

**Isto é um projeto de estudo feito nas horas vagas.** Não é, e não pretende ser, um produto real para vender, hospedar em produção ou colocar na frente de clientes. Não há SLA, não há suporte, não há garantia de que qualquer coisa funcione amanhã — inclusive porque a API do Apify muda o contrato do actor sem avisar e já quebrou o projeto inteiro uma vez.

O objetivo é **aprender na prática** as partes chatas e importantes de um projeto de IA bem estruturado: filas, rate limit, cotas, mensageria, e-mails, guardrails em volta de LLM, observabilidade, testes e tudo mais que separa um script de um sistema. Aqui é onde essas ideias são testadas com calma, sem pressa e sem cobrança de cliente.

> Em resumo: **não é um produto, é um laboratório.** Se algo aqui te servir de base para algo seu, ótimo. Só não espere que esteja pronto para o mundo real.

---

## 📸 Telas

| Login / Cadastro | Leads |
| :---: | :---: |
| ![Login](docs/screenshots/login.png) | ![Leads](docs/screenshots/leads.png) |

| Escavador | Gerador de bio |
| :---: | :---: |
| ![Escavador](docs/screenshots/escavador.png) | ![Gerador](docs/screenshots/gerador.png) |

| Abordagem (copiloto) |
| :---: |
| ![Abordagem](docs/screenshots/abordagem.png) |

---

## 🧭 O que é o SysLink

O SysLink é uma ferramenta para quem vende serviços pela internet (páginas de vendas, portfólios, sistemas, link trees) organizar o trabalho de prospecção e fechamento:

1. **Achar leads** — informar um nicho e o Escavador busca perfis reais no Instagram (Apify + Tavily em paralelo), classifica cada um com IA (produto provável, dificuldade, confiança) e entrega em cards prontos para aceitar ou rejeitar.
2. **Gerenciar funil** — cada lead aceito vira uma linha na tabela, com status, dificuldade, produto, último contato, motivo da perda e exportação em CSV.
3. **Gerar o site** — o Gerador monta a página de link na bio em tempo real (prévia ao vivo) e exporta o `index.html` pronto para publicar.
4. **Conduzir a conversa** — o copiloto de Abordagem recebe a mensagem do cliente e devolve a sugestão de resposta do vendedor, com raciocínio curto, sempre dentro do preço e do script configurados.

A ideia de longo prazo é transformar isso num sistema onde **agentes de IA** fazem parte do trabalho: escavar, classificar, sugerir abordagem, gerar o site e até publicá-lo — com RAG sobre o histórico de conversas e sobre o material de vendas. O RAG sobre a base de leads já está no ar (pgvector, busca híbrida); o resto está no roadmap.

---

## ✅ O que já funciona

### Aplicação

- [x] **Conta multi-usuário completa** — cadastro, confirmação de e-mail, login (JWT de 7 dias, bcrypt), esqueci/redefinir senha, reenviar confirmação. Cada usuário vê só os próprios dados.
- [x] **Tela de Leads** — CRUD completo, colunas ordenáveis, filtros, badges de status/dificuldade, modal de criação/edição, exclusão com confirmação e exportação CSV (`;` para o Excel pt-BR).
- [x] **Escavador de leads** — busca nicho no Instagram via Apify **e** Tavily em paralelo, com união em round-robin, deduplicação por `@username` e falha de uma fonte que não derruba a outra. Classificação por IA em chunks paralelos.
- [x] **Cota diária de escavação** — teto de perfis por usuário por dia (janela de calendário BRT), reserva **atômica** no banco (corrida entre requests não estoura o limite) e devolução da cota quando a busca falha ou entrega menos do que o pedido. Só o que foi **entregue** é cobrado.
- [x] **Gerador de página bio** — formulário + prévia em tempo real (iframe com debounce), seletor de ícones (lucide + simple-icons), cor/tema/nicho, e exportação do `index.html` completo. 100% client-side.
- [x] **Copiloto de Abordagem** — cola a mensagem do cliente, devolve raciocínio + mensagem pronta para copiar; abre já com a ficha do lead (`?lead=<id>`), injeta os dados do vendedor, guarda o histórico por lead e lista as conversas existentes.
- [x] **Guardrail determinístico de preço** — todo valor monetário citado pela IA (na mensagem **e** no raciocínio) é conferido contra o preço configurado; divergiu, a resposta é bloqueada. Sem preço configurado, qualquer valor citado é bloqueado.
- [x] **E-mails transacionais** (Resend) — confirmação de conta e recuperação de senha, com modo dev que loga o link quando não há chave configurada.
- [x] **Painel LLMOps (`/llmops`)** — custo, latência (p50/p95), taxa de erro e tokens de **toda** chamada de IA, com abas de Visão geral, Custos, Qualidade, Guardrails e Requisições. Custo calculado por tabela local de preços (nunca copiado do provedor), teto diário de gasto por usuário (429 antes de gastar), 👍/👎 por resposta e eventos de segurança (401/429/cota/teto). Trace profundo opcional: Sentry e OpenTelemetry → Langfuse com uma env var.
- [x] **Tema escuro (padrão) e claro** com alternância na sidebar e sem flash de hidratação.

### RAG (busca avançada sobre a base de leads)

- [x] **RAG completo com pgvector** — o copiloto agora recupera contexto de um índice vetorial em vez de injetar tudo fixo. Busca **híbrida** (vetorial por similaridade de cosseno + lexical em português com stemming) fundida por **RRF** (Reciprocal Rank Fusion) para combinar os dois sinais. Chunks com `content_hash` para indexação incremental (evita re-embedar o que não mudou). Endpoints: `POST /api/v1/rag/search` e `POST /api/v1/rag/reindex`.
- [x] **Indexação incremental** — a cada reply do copiloto, o lead alvo é sincronizado de forma incremental (só o chunk de conversa que cresceu é re-embeddado). A base inteira é indexada uma vez via `POST /rag/reindex`; daí em diante o índice acompanha sozinho. Fallback determinístico: sem chave de embedding, a busca degrada para modo lexical sem quebrar.
- [x] **Contexto por retrieval** — o bloco do prompt do copiloto é montado por busca: a ficha do lead alvo vem fixada (chunk `ficha` buscado pelo `lead_id`) e entram os **3 casos semelhantes** de outros leads (objeção já tratada, conversa parecida), que dão à IA exemplos reais da base sem vazamento de dados.

### Assistente conversacional (tool use)

- [x] **Chat `/assistente`** — pergunta em linguagem natural sobre a própria base ("quais leads de Link Tree não fecharam?", "resume a conversa do Fulano", "como está o funil?"). O backend roda um **loop de function calling** em Python puro (sem LangGraph) sobre **sete ferramentas**: `buscar_leads`, `obter_lead`, `listar_conversas`, `ler_conversa`, `abrir_funil`, `buscar_conhecimento` (RAG híbrido) e `propor_alteracao_lead`. Toda ferramenta é escopada por `user_id`.
- [x] **Escrita com confirmação** — o modelo nunca altera nada: ele cria uma **proposta** (`assistant_actions`, com `antes`/`depois`, validade de 10 minutos e uso único) e a UI mostra um cartão `Confirmar`/`Descartar`. Só `status`, `motivo_perda` e `ultimo_contato` são alteráveis.
- [x] **Histórico persistido** — conversas em `assistant_threads` + `assistant_messages` (o servidor monta o contexto; a tela só manda a pergunta nova), com retenção de 90 dias.
- [x] **Transparência** — cada resposta lista as ferramentas consultadas, o tempo de cada uma e chips clicáveis para os leads citados; cada turno aparece no `/llmops` com `feature="assistente"`.
- [x] **Feedback por resposta** — 👍/👎 em cada resposta com `call_id`, reusando `POST /llmops/feedback`; o voto é reidratado ao reabrir a conversa e aparece na aba Qualidade do painel.
- [x] **Modelo próprio e gratuito** — `AI_ASSISTANT_*` apontam para a mesma OpenRouter do copiloto (por padrão `nvidia/nemotron-3.5-lightning:free`, que suporta tool calling); sem `AI_ASSISTANT_API_KEY`, a chave usada é a `OPENROUTER_API_KEY`.

### Engenharia

- [x] **Arquitetura em camadas** — `routes → services → repositories`, sem SQL nem regra de negócio na camada HTTP.
- [x] **Rate limit** — janela deslizante de 60s: **5 req/min por IP** nos endpoints públicos de auth e **100 req/min por usuário** nas rotas autenticadas, com `Retry-After` no 429.
- [x] **Erros padronizados RFC 7807** (`application/problem+json`) em **todos** os endpoints, com `request_id` no corpo para correlacionar com o log. Stack trace nunca vai para o cliente.
- [x] **Logging estruturado** — `structlog` em JSON, `RequestIDMiddleware` propagando `x-request-id`, redação de PII (senha, token, e-mail → `[REDACTED_*]`).
- [x] **Validação rígida** — schema Pydantic em todo endpoint (`extra="forbid"`), normalização de enums que vêm da IA, parser de JSON tolerante a retries e fallback de prosa.
- [x] **TDD** — **415 testes** no backend, cobrindo auth, rate limit, cota, escavador, settings, mensagens, guardrails, RAG, LLMOps e assistente. Os testes não dependem de rede nem de chave de API; os 6 de integração do pgvector rodam à parte, contra um banco descartável.
- [x] **Tipos gerados do OpenAPI** no frontend (`openapi-typescript`), lint/format com Biome.
- [x] **Docker Compose** com três serviços (`db`, `backend`, `frontend`), healthcheck no Postgres e volumes de dev com hot reload.
- [x] **Isolamento por usuário em toda query** — lead ou conversa de outro usuário devolve 404, sem vazar existência.

---

## ❌ O que falta

Nada abaixo está pronto; boa parte é intencional (é o que torna o projeto interessante de construir):

- [ ] **Filas / processamento assíncrono** — escavação, classificação e envio de e-mail rodam síncronos dentro da request. Falta uma fila de verdade (Redis + worker) para não amarrar o event loop nem o timeout do usuário.
- [ ] **Mensageria e notificações** — existe histórico de conversa, mas não existe notificação, webhook nem evento publicado para outros sistemas consumirem.
- [ ] **Agentes de IA / LangChain** — a orquestração é chamada direta à API da OpenRouter. Falta introduzir LangChain/LangGraph com agentes que executem passos (escavar → classificar → sugerir → gerar site) com ferramentas e estado.
- [ ] **Publicação dos sites** — o Gerador baixa um `index.html`; não há deploy, domínio nem hospedagem automatizada do site gerado.
- [ ] **Migrações de banco** — o Alembic está no `requirements` mas não está ligado; hoje o schema nasce do `create_all` + dois `ALTER TABLE` defensivos no lifespan.
- [ ] **CI/CD** — não há pipeline rodando lint, testes e build a cada push.
- [ ] **Observabilidade em produção** — Sentry e OpenTelemetry já estão ligados por env var (`SENTRY_DSN`, `OTEL_EXPORTER_OTLP_ENDPOINT`), mas não há ambiente de produção nem alerta externo configurado (os alertas do painel são regras de leitura).
- [ ] **LGPD** — faltam consentimento explícito, direito ao esquecimento (`DELETE /users/{id}/data`), soft delete/anonimização, política de retenção e termos de privacidade.
- [ ] **Deploy** — roda só local via Docker Compose. Não há ambiente de produção.

---

## 🗺️ Roadmap curto

Ordem provável, sem promessa de prazo (nas horas vagas, lembra?):

| # | O que | Por quê |
|---|-------|---------|
| 1 | **Alembic ligado** (substituir `create_all`) | Sem isso qualquer mudança de schema em base existente quebra na mão |
| 2 | **CI no GitHub Actions** (Biome + pytest + build) | Proteger os 372 testes que já existem (hoje só o eval de promptfoo tem workflow) |
| 3 | **Fila para escavação e e-mails** (Redis + worker) | Tirar trabalho lento de dentro da request |
| 4 | **LangChain / LangGraph** com agentes e ferramentas | Escapar do "chama a API e reza" e virar orquestração com estado |
| 5 | **Gerar e publicar o site automaticamente** | Fechar o ciclo: lead → proposta → link no ar |
| 6 | **Golden set de RAG** (20–30 leads reais anonimizados + Ragas no pytest) | Medir qualidade do retrieval antes de mexer em chunking/embedding |
| 7 | **LGPD** (esquecimento, retenção, termos) | Obrigatório antes de qualquer coisa parecida com produção |

---

## 🛠 Como rodar

Requisitos: **Docker** e **Docker Compose**.

```bash
# 1. Clonar e entrar
git clone <repo-url>
cd SysLink

# 2. Configurar o ambiente
cp .env.example .env
# edite .env — no mínimo DB_*, SECRET_KEY e as chaves que quiser usar

# 3. Subir tudo (db + backend + frontend)
docker compose up -d --build

# 4. Abrir
# Frontend: http://localhost:3000
# API:      http://localhost:8000  (docs em /docs)
# Health:   http://localhost:8000/health
```

Sem chaves de API o sistema sobe mesmo assim: a busca usa só a fonte configurada, a classificação/IA cai com 502 amigável e os e-mails são logados no console no modo dev (com o link de confirmação, para você conseguir avançar).

Para o RAG em modo híbrido, preencha `EMBEDDING_*` com qualquer API compatível com `POST /embeddings` e chame `POST /api/v1/rag/reindex` uma vez. `EMBEDDING_DIMENSIONS` precisa bater com a coluna `vector(N)` do banco; trocar exige recriar a coluna e reindexar.

O painel **LLMOps** (`/llmops`) funciona sem configuração extra: `LLMOPS_DAILY_BUDGET_USD` liga o teto diário de gasto (429 antes de gastar) e `LLMOPS_STORE_PROMPTS=true` guarda o preview de prompt/resposta (desligado por padrão: é PII). Trace profundo é opcional — `SENTRY_DSN` para exceções e `OTEL_EXPORTER_OTLP_ENDPOINT` + `OTEL_EXPORTER_OTLP_HEADERS` para enviar os spans `llm.<feature>` a um Collector/Langfuse. `LLMOPS_RETENTION_DAYS` (90) purga o histórico no startup.

### Testes

```bash
cd backend
pytest            # 415 testes, ~40s, sem rede e sem chaves

# Integração do pgvector: sobe um Postgres descartável (porta 55433, tmpfs)
docker compose --profile test up -d db_test
pytest tests/test_rag_postgres.py
```

### Frontend

```bash
cd frontend
npm install
npm run dev       # http://localhost:3000
npm run lint      # Biome
npm run api:sync  # regera src/api/generated.ts a partir do OpenAPI
```

---

## 📚 Stack

| Camada | Tecnologia |
|--------|-----------|
| Frontend | **Next.js 15** (App Router) + **TypeScript** + React 19 |
| Backend | **FastAPI** (Python 3.12) em camadas `routes → services → repositories` |
| Banco | **PostgreSQL 16 + pgvector** (busca vetorial do RAG) |
| Orquestração | **Docker Compose** (db + backend + frontend) |
| IA | **OpenRouter** — Nemotron (chat, classificação e embeddings) |
| Scraping | **Apify** (`instagram-search-scraper`) |
| Busca web | **Tavily** (restrita a `instagram.com`, em paralelo à Apify) |
| E-mails | **Resend** |
| Auth | JWT (python-jose) + bcrypt (passlib) + verificação de e-mail |
| Logs / Erros | structlog (JSON) + `request_id` + RFC 7807 problem+json |
| LLMOps | tabelas `ai_calls`/`llm_prices`/`external_costs`/`ai_feedback`/`security_events` + tela `/llmops` |
| Observabilidade | structlog + Sentry e OpenTelemetry/OTLP (Langfuse) **opcionais por env var** |
| Testes | **pytest** (TDD, 415 testes + 6 de integração com pgvector) |
| Lint / Format | **Biome** (frontend) |

**Planejado, ainda não usado:** LangChain / LangGraph (agentes), Redis (filas), Alembic (migrações).

---

## 🗂 Estrutura do projeto

```
SysLink/
├── docker-compose.yml       # db + backend + frontend
├── .env.example             # todas as variáveis documentadas
├── Contexto_IA.md           # documentação técnica detalhada (atualizada a cada mudança)
│
├── backend/
│   └── app/
│       ├── routes/          # só HTTP: validação e chamada de service
│       ├── services/        # regra de negócio (escavador, cota, copiloto, auth, RAG…)
│       ├── repositories/    # queries SQLAlchemy — sempre filtradas por user_id
│       ├── models/          # users, leads, quotas, settings, messages, lead_chunks,
│       │                    # ai_calls, llm_prices, external_costs, ai_feedback, security_events
│       ├── schemas/         # schemas Pydantic de request/response
│       ├── dependencies/    # autenticação e rate limit
│       ├── exceptions/      # erros de negócio (quota, rate limit, conflito…)
│       └── prompts/         # contexto de vendas do copiloto
│   ├── evals/               # promptfoo.yaml + dataset do copiloto (eval no CI)
│   └── tests/               # 372 testes pytest (6 de integração pgvector)
│
└── frontend/
    └── src/
        ├── app/(app)/       # leads, escavador, gerador, autenticado
        ├── app/(auth)/      # login, cadastro, confirmar, recuperar senha
        ├── api/             # cliente fetch + tipos gerados do OpenAPI
        ├── components/      # Sidebar, modais, badges, IconPicker…
        └── styles/          # tokens de tema (escuro/claro) + global
```

---

## 📖 Documentação

O arquivo [`Contexto_IA.md`](Contexto_IA.md) é a documentação técnica viva do projeto — stack, endpoints, decisões, gotchas e pendências, atualizada a cada mudança relevante. Se algo aqui estiver desatualizado, provavelmente ele está certo e este README não.

---

<p align="center">
  <sub>Projeto pessoal, feito nas horas vagas. Sem produto, sem SLA, sem promessa. Só curiosidade e café.</sub>
</p>
