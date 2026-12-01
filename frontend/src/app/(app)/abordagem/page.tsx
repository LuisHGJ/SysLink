"use client";

import {
  clearConversation,
  leadsApi,
  listConversations,
  loadConversation,
  saveMessage,
  settingsApi,
} from "@/api/client";
import type { ConversationSummary, StoredMessage } from "@/api/client";
import { generateReply, sendFeedback } from "@/api/messages";
import type { ChatMessage, FeedbackRating } from "@/api/messages";
import type { Lead } from "@/api/types";
import { useRouter } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import styles from "./page.module.css";

/** Uma entrada do chat: a fala do cliente ou a sugestão devolvida pela IA. */
type Entry = {
  id: number;
} & (
  | { kind: "cliente"; texto: string }
  | {
      kind: "sugestao";
      raciocinio: string;
      mensagem: string;
      /** Id da chamada de IA — só a sugestão gerada pela IA tem (a abertura
       *  é script local, então não recebe 👍/👎). */
      callId?: number | null;
      /** Voto que voltou do histórico (para o botão já aparecer marcado). */
      voto?: FeedbackRating | null;
    }
);

/** Histórico no formato da API (cliente→user, vendedor→assistant no backend). */
function toHistory(entries: Entry[]): ChatMessage[] {
  return entries.map((entry) =>
    entry.kind === "cliente"
      ? { autor: "cliente", texto: entry.texto }
      : { autor: "vendedor", texto: entry.mensagem },
  );
}

/** Converte uma mensagem salva no histórico para o formato Entry. */
function fromApiMessage(m: StoredMessage, id: number): Entry {
  if (m.autor === "cliente") {
    return { id, kind: "cliente", texto: m.texto };
  }
  return {
    id,
    kind: "sugestao",
    raciocinio: m.raciocinio ?? "",
    mensagem: m.texto,
    callId: m.call_id ?? null,
    voto: m.rating === "up" || m.rating === "down" ? m.rating : null,
  };
}

/** Primeira abordagem pronta — o vendedor se apresenta em uma linha, elogia
 * algo real do perfil do lead e oferece a página FEITA SOB MEDIDA. A página
 * ainda não existe: ele diz que PODE fazer caso o lead queira — nunca afirma
 * que já entregou uma amostra. Sem link e sem preço (etapa 1 do script).
 * Variáveis preenchidas: nome do vendedor + instagram/empresa do lead.
 */
function buildOutreach(l: Lead, vendedor: string): { raciocinio: string; mensagem: string } {
  const apresentacao = vendedor.trim()
    ? `Sou ${vendedor.trim()}, trabalho com desenvolvimento de sites`
    : "Trabalho com desenvolvimento de sites";
  const perfil = l.instagram
    ? `(@${l.instagram.replace(/^@/, "")})`
    : l.empresa
      ? `(${l.empresa})`
      : null;
  const elogio = perfil
    ? `Vi o perfil de vocês ${perfil} e achei o trabalho espetacular!`
    : "Vi o perfil de vocês e achei o trabalho espetacular!";

  return {
    raciocinio:
      "Etapa 1 (abertura): apresentação em uma linha, elogio real ao perfil e oferta de fazer a página sob medida, sem link e sem preço.",
    mensagem: [
      `Oi, tudo bem? ${apresentacao} 😊 ${elogio}`,
      "Posso fazer uma versão da página de link na bio de vocês do jeito que vocês quiserem, troco a foto, as cores, a estética geral e personalizo tudo do seu jeito.",
      "Se tiverem interesse, é só falar que eu começo. Agradeço desde já!",
    ].join("\n\n"),
  };
}

/** Persiste a abertura da conversa no histórico do lead (melhor-esforço).
 *
 *  Fica FORA do componente: é estável entre renders, então não entra nas
 *  deps do useEffect. O save avulso é idempotente no servidor — o duplo-run
 *  do StrictMode (dev) não duplica a mensagem.
 */
function persistOutreach(entry: Entry, leadId: number): void {
  if (entry.kind !== "sugestao") return;
  saveMessage({
    autor: "vendedor",
    texto: entry.mensagem,
    raciocinio: entry.raciocinio,
    lead_id: leadId,
  }).catch(() => {
    // Falha silenciosa — a conversa segue na tela mesmo sem persistir.
  });
}

export default function AbordagemPage() {
  // ── Configuração ──────────────────────────────────────────────
  const [preco, setPreco] = useState("");
  const [nome, setNome] = useState("");
  const [empresa, setEmpresa] = useState("");
  const [tom, setTom] = useState("");
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);
  const [configError, setConfigError] = useState<string | null>(null);
  /** Qual painel a coluna esquerda mostra: configuração ou conversas. */
  const [leftPanel, setLeftPanel] = useState<"config" | "leads">("config");
  /** true quando o GET /settings terminou (sucesso ou falha) — trava a abertura. */
  const [settingsLoaded, setSettingsLoaded] = useState(false);
  /** true quando o histórico do lead terminou de carregar — só então a
   *  abertura automática pode ser criada (senão ela brigaria com o histórico). */
  const [historyLoaded, setHistoryLoaded] = useState(false);

  // ── Conversas com histórico (painel "Leads") ──────────────────
  const [conversations, setConversations] = useState<ConversationSummary[]>([]);
  const [convLoading, setConvLoading] = useState(false);
  const [convError, setConvError] = useState<string | null>(null);

  // ── Chat ──────────────────────────────────────────────────────
  const [entries, setEntries] = useState<Entry[]>([]);
  const [input, setInput] = useState("");
  const [loading, setLoading] = useState(false);
  const [chatError, setChatError] = useState<string | null>(null);
  const [copiedId, setCopiedId] = useState<number | null>(null);
  /** Voto já enviado por entrada (id da entrada → 👍/👎). */
  const [votos, setVotos] = useState<Record<number, FeedbackRating>>({});

  // ── Lead aberto (?lead=<id> na URL — vem do botão da tabela ou do
  //    clique na lista de conversas). Estado, não leitura única da montagem,
  //    para permitir trocar de conversa sem recarregar a página.
  const [leadId, setLeadId] = useState<number | null>(null);
  const [lead, setLead] = useState<Lead | null>(null);
  const [leadLoading, setLeadLoading] = useState(false);
  const [leadError, setLeadError] = useState<string | null>(null);

  const nextId = useRef(0);
  const listRef = useRef<HTMLDivElement>(null);
  const router = useRouter();

  // Lê ?lead=<id> na montagem. Uso `window.location` de propósito:
  // `useSearchParams` exigiria uma <Suspense> boundary nesta rota estática.
  useEffect(() => {
    const raw = new URLSearchParams(window.location.search).get("lead");
    if (!raw) return;
    const id = Number(raw);
    if (!Number.isInteger(id) || id < 1) return;
    setLeadId(id);
  }, []);

  // Trocou o lead (clique na lista, query da URL ou remoção do chip):
  // reseta o chat e carrega ficha + histórico da nova conversa. Tudo é
  // cancelável — trocas rápidas de lead não deixam resposta velha
  // sobrescrever a nova.
  useEffect(() => {
    setEntries([]);
    // Votos são por entrada da conversa aberta: trocar de lead zera a mapa.
    setVotos({});
    setHistoryLoaded(false);
    setLead(null);
    setLeadError(null);
    setChatError(null);
    if (leadId === null) {
      setLeadLoading(false);
      return;
    }

    let cancelled = false;
    setLeadLoading(true);
    leadsApi
      .get(leadId)
      .then((l) => {
        if (!cancelled) setLead(l);
      })
      .catch((err) => {
        if (!cancelled) {
          setLeadError(err instanceof Error ? err.message : "Lead não encontrado");
        }
      })
      .finally(() => {
        if (!cancelled) setLeadLoading(false);
      });
    // Carrega o histórico salvo desta conversa — é ele que faz a conversa
    // reaparecer ao reabrir o lead. Falha (lead alheio/rede) não quebra a
    // tela: a conversa simplesmente começa do zero.
    loadConversation(leadId)
      .then((messages) => {
        if (cancelled || messages.length === 0) return;
        // Reidrata o voto junto com a mensagem: a sugestão recarregada
        // continua avaliável e o 👍/👎 já aparece no estado certo.
        const carregadas = messages.map((m) => fromApiMessage(m, nextId.current++));
        const votosAnteriores: Record<number, FeedbackRating> = {};
        for (const entry of carregadas) {
          if (entry.kind === "sugestao" && entry.voto) {
            votosAnteriores[entry.id] = entry.voto;
          }
        }
        setEntries(carregadas);
        setVotos(votosAnteriores);
      })
      .catch(() => {
        // sem histórico salvo (ou lead não encontrado) → conversa nova
      })
      .finally(() => {
        if (!cancelled) setHistoryLoaded(true);
      });
    return () => {
      cancelled = true;
    };
  }, [leadId]);

  // Busca as conversas com histórico sempre que o painel "Leads" abre.
  useEffect(() => {
    if (leftPanel !== "leads") return;
    let cancelled = false;
    setConvLoading(true);
    setConvError(null);
    listConversations()
      .then((items) => {
        if (!cancelled) setConversations(items);
      })
      .catch((err) => {
        if (!cancelled) {
          setConvError(err instanceof Error ? err.message : "Erro ao carregar as conversas");
        }
      })
      .finally(() => {
        if (!cancelled) setConvLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [leftPanel]);

  // Carrega as configurações ao abrir a tela (falha só avisa, não quebra).
  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const s = await settingsApi.get();
        if (cancelled) return;
        setPreco(s.preco === null ? "" : String(s.preco));
        setNome(s.nome_vendedor ?? "");
        setEmpresa(s.empresa ?? "");
        setTom(s.tom_voz ?? "");
      } catch (err) {
        if (!cancelled) {
          setConfigError(err instanceof Error ? err.message : "Erro ao carregar as configurações");
        }
      } finally {
        if (!cancelled) setSettingsLoaded(true);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  // Primeira abordagem pronta: com o lead, as configurações E o histórico
  // carregados, o chat começa com a sugestão de abertura (etapa 1). Esperar
  // `historyLoaded` é o que impede a abertura de sobrescrever uma conversa
  // salva — a entrada é criada só se o histórico estiver vazio.
  useEffect(() => {
    if (!lead || !settingsLoaded || !historyLoaded || entries.length > 0) return;
    const abertura: Entry = {
      id: nextId.current++,
      kind: "sugestao",
      ...buildOutreach(lead, nome),
    };
    setEntries([abertura]);
    persistOutreach(abertura, lead.id);
  }, [lead, settingsLoaded, historyLoaded, entries, nome]);

  // Rola o chat para a última mensagem quando chega conteúdo novo.
  useEffect(() => {
    if (entries.length === 0 && !loading) return;
    const el = listRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [entries, loading]);

  const precoConfigurado = preco.trim() !== "";

  function touchConfig() {
    setSaved(false);
    setConfigError(null);
  }

  async function handleSave() {
    const textoPreco = preco.trim().replace(",", ".");
    if (textoPreco !== "" && (Number.isNaN(Number(textoPreco)) || Number(textoPreco) < 0)) {
      setConfigError("Preço inválido. Use apenas números (ex.: 97 ou 97,50).");
      return;
    }
    setSaving(true);
    setSaved(false);
    setConfigError(null);
    try {
      await settingsApi.update({
        preco: textoPreco === "" ? null : Number(textoPreco),
        nome_vendedor: nome.trim() || null,
        empresa: empresa.trim() || null,
        tom_voz: tom.trim() || null,
      });
      setSaved(true);
    } catch (err) {
      setConfigError(err instanceof Error ? err.message : "Erro ao salvar");
    } finally {
      setSaving(false);
    }
  }

  async function handleSend() {
    const texto = input.trim();
    if (!texto || loading) return;

    // A mensagem colada vira o último turno do histórico (a IA responde
    // como o vendedor); se falhar, ela volta para o campo.
    const clienteEntry: Entry = { id: nextId.current++, kind: "cliente", texto };
    const proximo = [...entries, clienteEntry];
    setEntries(proximo);
    setInput("");
    setChatError(null);
    setCopiedId(null);
    setLoading(true);
    try {
      const reply = await generateReply(toHistory(proximo), lead?.id);
      setEntries((prev) => [
        ...prev,
        {
          id: nextId.current++,
          kind: "sugestao",
          raciocinio: reply.raciocinio,
          mensagem: reply.mensagem,
          callId: reply.call_id,
        },
      ]);
      // O histórico é persistido pelo BACKEND no próprio /reply (fala do
      // cliente + sugestão, num commit só) — nada a salvar daqui.
    } catch (err) {
      // Devolve o texto ao campo: o histórico fica como estava antes do envio.
      setEntries((prev) => prev.filter((e) => e.id !== clienteEntry.id));
      setInput(texto);
      setChatError(err instanceof Error ? err.message : "Erro ao gerar a resposta");
    } finally {
      setLoading(false);
    }
  }

  async function handleFeedback(entry: Entry, rating: FeedbackRating) {
    if (entry.kind !== "sugestao" || !entry.callId) return;
    const anterior = votos[entry.id];
    // Otimista: o voto aparece na hora; falha desfaz e avisa.
    setVotos((prev) => ({ ...prev, [entry.id]: rating }));
    try {
      await sendFeedback(entry.callId, rating);
    } catch (err) {
      setVotos((prev) => {
        const proximo = { ...prev };
        if (anterior) proximo[entry.id] = anterior;
        else delete proximo[entry.id];
        return proximo;
      });
      setChatError(err instanceof Error ? err.message : "Erro ao registrar a avaliação");
    }
  }

  async function handleCopy(entry: Entry) {
    if (entry.kind !== "sugestao") return;
    try {
      await navigator.clipboard.writeText(entry.mensagem);
      setCopiedId(entry.id);
      setTimeout(() => setCopiedId(null), 2000);
    } catch {
      setChatError("Não foi possível copiar automaticamente. Selecione o texto e copie.");
    }
  }

  function handleReset() {
    setChatError(null);
    setCopiedId(null);
    setVotos({});
    // Com lead acoplado, a conversa salva é APAGADA (para não voltar no
    // reload) e recomeça pela abertura pronta; sem lead, fica vazio.
    if (lead) {
      clearConversation(lead.id).catch(() => {
        // Falha silenciosa: a tela reinicia mesmo se o apagar falhar.
      });
      const abertura: Entry = {
        id: nextId.current++,
        kind: "sugestao",
        ...buildOutreach(lead, nome),
      };
      setEntries([abertura]);
      persistOutreach(abertura, lead.id);
      return;
    }
    setEntries([]);
  }

  /** Desacopla o lead da conversa e limpa a query da URL. */
  function clearLead() {
    setLeadId(null);
    setLeadError(null);
    router.replace("/abordagem");
  }

  /** Abre a conversa do lead: muda o estado (recarrega o chat) e a URL
   *  (para o endereço continuar compartilhável/recarregável). */
  function openLead(id: number) {
    setLeadId(id);
    setLeadError(null);
    router.replace(`/abordagem?lead=${id}`);
  }

  return (
    <main className={styles.container}>
      {/* ── Header ────────────────────────────────────────────── */}
      <header className={styles.header}>
        <div>
          <h1 className={styles.title}>Abordagem</h1>
          <p className={styles.subtitle}>
            Copiloto de vendas. Cole o que o cliente disse e receba a resposta pronta para enviar
          </p>
        </div>
        {!precoConfigurado && (
          <span className={styles.warningBadge} title="Configure o preço ao lado">
            Preço não configurado. A IA não cita valores
          </span>
        )}
      </header>

      <div className={styles.columns}>
        {/* ── Coluna esquerda: switch Config/Leads + painel ──────── */}
        <div className={styles.configColumn}>
          <div className={styles.switchRow}>
            <button
              type="button"
              className={`${styles.switchBtn} ${leftPanel === "config" ? styles.switchBtnActive : ""}`}
              aria-pressed={leftPanel === "config"}
              onClick={() => setLeftPanel("config")}
            >
              Configuração
            </button>
            <button
              type="button"
              className={`${styles.switchBtn} ${leftPanel === "leads" ? styles.switchBtnActive : ""}`}
              aria-pressed={leftPanel === "leads"}
              onClick={() => setLeftPanel("leads")}
            >
              Leads
            </button>
          </div>

          {/* ── Painel de conversas com histórico ────────────────── */}
          {leftPanel === "leads" && (
            <aside className={styles.configPanel}>
              <h2 className={styles.panelTitle}>Conversas</h2>
              <p className={styles.panelHint}>
                Leads com quem você já conversou aqui. Clique para abrir a conversa ao lado.
              </p>

              {convLoading && <p className={styles.panelHint}>Carregando conversas...</p>}

              {convError && (
                <div className={styles.errorBanner}>
                  <span>{convError}</span>
                  <button type="button" onClick={() => setConvError(null)}>
                    ✕
                  </button>
                </div>
              )}

              {!convLoading && !convError && conversations.length === 0 && (
                <p className={styles.panelHint}>
                  Nenhuma conversa ainda. Abra um lead pela tabela para começar.
                </p>
              )}

              {!convLoading && !convError && conversations.length > 0 && (
                <ul className={styles.leadList}>
                  {conversations.map((conv) => (
                    <li key={conv.lead_id}>
                      <button
                        type="button"
                        className={`${styles.leadItem} ${leadId === conv.lead_id ? styles.leadItemActive : ""}`}
                        aria-current={leadId === conv.lead_id ? "true" : undefined}
                        onClick={() => openLead(conv.lead_id)}
                      >
                        <span className={styles.leadItemNome}>{conv.nome}</span>
                        <span className={styles.leadItemMeta}>
                          {conv.instagram ?? conv.empresa ?? "sem @"} · {conv.produto} ·{" "}
                          {conv.total} {conv.total === 1 ? "mensagem" : "mensagens"}
                        </span>
                      </button>
                    </li>
                  ))}
                </ul>
              )}
            </aside>
          )}

          {/* ── Configuração ─────────────────────────────────────── */}
          {leftPanel === "config" && (
            <aside className={styles.configPanel}>
              <h2 className={styles.panelTitle}>Configuração</h2>
              <p className={styles.panelHint}>
                Estes dados vão direto para a IA. O preço é usado exatamente como está aqui. A
                mensagem com outro valor é bloqueada.
              </p>

              <div className={styles.field}>
                <label className={styles.label} htmlFor="preco">
                  Preço do site de bio
                </label>
                <input
                  id="preco"
                  className={styles.input}
                  type="text"
                  inputMode="decimal"
                  value={preco}
                  onChange={(e) => {
                    setPreco(e.target.value);
                    touchConfig();
                  }}
                  placeholder="Ex.: 97 ou 1200,50"
                />
              </div>

              <div className={styles.field}>
                <label className={styles.label} htmlFor="nome">
                  Seu nome
                </label>
                <input
                  id="nome"
                  className={styles.input}
                  type="text"
                  value={nome}
                  onChange={(e) => {
                    setNome(e.target.value);
                    touchConfig();
                  }}
                  placeholder="Como você se apresenta"
                  maxLength={255}
                />
              </div>

              <div className={styles.field}>
                <label className={styles.label} htmlFor="empresa">
                  Empresa
                </label>
                <input
                  id="empresa"
                  className={styles.input}
                  type="text"
                  value={empresa}
                  onChange={(e) => {
                    setEmpresa(e.target.value);
                    touchConfig();
                  }}
                  placeholder="Opcional"
                  maxLength={255}
                />
              </div>

              <div className={styles.field}>
                <label className={styles.label} htmlFor="tom">
                  Tom de voz
                </label>
                <textarea
                  id="tom"
                  className={styles.textarea}
                  value={tom}
                  onChange={(e) => {
                    setTom(e.target.value);
                    touchConfig();
                  }}
                  placeholder="Ex.: direto e esportivo, sem formalidade"
                  rows={3}
                  maxLength={500}
                />
              </div>

              {configError && (
                <div className={styles.errorBanner}>
                  <span>{configError}</span>
                  <button type="button" onClick={() => setConfigError(null)}>
                    ✕
                  </button>
                </div>
              )}

              <div className={styles.saveRow}>
                <button
                  type="button"
                  className={styles.saveBtn}
                  onClick={handleSave}
                  disabled={saving}
                >
                  {saving ? "Salvando..." : "Salvar"}
                </button>
                {saved && <span className={styles.savedFlag}>Ⓛ Salvo</span>}
              </div>
            </aside>
          )}
        </div>

        {/* ── Chat (coluna direita — sempre visível) ────────────── */}
        <section className={styles.chatPanel}>
          <div className={styles.chatHeader}>
            <span className={styles.chatTitle}>Conversa</span>
            <div className={styles.chatHeaderRight}>
              {leadLoading && <span className={styles.leadChip}>Carregando lead...</span>}
              {leadError && <span className={styles.leadChipError}>{leadError}</span>}
              {lead && (
                <span className={styles.leadChip} title={lead.instagram ?? lead.nome}>
                  <span className={styles.leadChipText}>
                    <strong>{lead.nome}</strong>
                    <span className={styles.leadChipMeta}>
                      {lead.instagram ?? "sem @"} · {lead.produto}
                    </span>
                  </span>
                  <button
                    type="button"
                    className={styles.leadChipBtn}
                    onClick={clearLead}
                    aria-label="Remover lead da conversa"
                    title="Continuar sem lead específico"
                  >
                    ✕
                  </button>
                </span>
              )}
              {entries.length > 0 && (
                <button type="button" className={styles.resetBtn} onClick={handleReset}>
                  Nova conversa
                </button>
              )}
            </div>
          </div>

          <div className={styles.messages} ref={listRef}>
            {entries.length === 0 && !loading && (
              <div className={styles.empty}>
                <p>
                  {lead
                    ? leftPanel === "config"
                      ? `Conversa com ${lead.nome}. Configure o preço e o tom de voz à esquerda ou cole a primeira mensagem do cliente abaixo.`
                      : `Conversa com ${lead.nome}. Histórico da conversa em exibição.`
                    : leftPanel === "config"
                      ? "Cole a primeira mensagem do cliente abaixo."
                      : "Histórico da conversa. Mensagens trocadas anteriormente."}
                </p>
                <p>A IA reage com o raciocínio da etapa e a mensagem pronta para copiar.</p>
              </div>
            )}

            {entries.map((entry) =>
              entry.kind === "cliente" ? (
                <div key={entry.id} className={styles.clienteBlock}>
                  <span className={styles.msgRole}>Cliente</span>
                  <div className={styles.clienteBubble}>{entry.texto}</div>
                </div>
              ) : (
                <div key={entry.id} className={styles.sugestaoBlock}>
                  <span className={styles.msgRole}>Sugestão da IA</span>
                  <div className={styles.sugestaoCard}>
                    <p className={styles.raciocinio}>{entry.raciocinio}</p>
                    <p className={styles.mensagem}>{entry.mensagem}</p>
                    <div className={styles.sugestaoAcoes}>
                      <button
                        type="button"
                        className={styles.copyBtn}
                        onClick={() => handleCopy(entry)}
                      >
                        {copiedId === entry.id ? "✓ Copiado" : "Copiar mensagem"}
                      </button>
                      {entry.callId ? (
                        <div className={styles.votos} aria-label="Avaliar a sugestão">
                          <button
                            type="button"
                            className={`${styles.votoBtn} ${
                              votos[entry.id] === "up" ? styles.votoAtivo : ""
                            }`}
                            aria-pressed={votos[entry.id] === "up"}
                            onClick={() => handleFeedback(entry, "up")}
                            title="Resposta útil"
                          >
                            👍
                          </button>
                          <button
                            type="button"
                            className={`${styles.votoBtn} ${
                              votos[entry.id] === "down" ? styles.votoAtivo : ""
                            }`}
                            aria-pressed={votos[entry.id] === "down"}
                            onClick={() => handleFeedback(entry, "down")}
                            title="Resposta ruim"
                          >
                            👎
                          </button>
                        </div>
                      ) : null}
                    </div>
                  </div>
                </div>
              ),
            )}

            {loading && (
              <div className={styles.loadingRow}>
                <div className={styles.spinner} /> <span>Gerando resposta...</span>
              </div>
            )}
          </div>

          {chatError && (
            <div className={styles.errorBanner}>
              <span>{chatError}</span>
              <button type="button" onClick={() => setChatError(null)}>
                ✕
              </button>
            </div>
          )}

          <div className={styles.composer}>
            <textarea
              className={styles.composerInput}
              value={input}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey) {
                  e.preventDefault();
                  handleSend();
                }
              }}
              placeholder="Cole aqui o que o cliente disse... (Enter envia, Shift+Enter quebra linha)"
              rows={3}
              disabled={loading}
            />
            <button
              type="button"
              className={styles.sendBtn}
              onClick={handleSend}
              disabled={loading || !input.trim()}
            >
              {loading ? "Gerando..." : "Gerar resposta"}
            </button>
          </div>
        </section>
      </div>
    </main>
  );
}
