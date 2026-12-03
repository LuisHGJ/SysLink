"use client";

import { assistantApi } from "@/api/assistant";
import type { Citation, PendingAction, ThreadSummary, ToolTrace } from "@/api/assistant";
import { ApiError } from "@/api/client";
import { sendFeedback } from "@/api/messages";
import type { FeedbackRating } from "@/api/messages";
import { AssistantMessage } from "@/components/AssistantMessage";
import { ConfirmActionCard } from "@/components/ConfirmActionCard";
import { ToolTrace as ToolTraceList } from "@/components/ToolTrace";
import { useCallback, useEffect, useRef, useState } from "react";

import styles from "./page.module.css";

/** Proposta já resolvida na tela (confirmada ou descartada). */
type ActionState = PendingAction & {
  resolvida?: "confirmada" | "descartada";
};

type Entry = {
  id: number;
  role: "user" | "assistant";
  content: string;
  ferramentas?: ToolTrace[] | null;
  citacoes?: Citation[] | null;
  acao?: ActionState | null;
  /** Chamada de IA do turno — habilita o 👍/👎. */
  callId?: number | null;
  /** Voto já dado (do histórico ou desta sessão). */
  voto?: FeedbackRating | null;
};

const SUGESTOES = [
  "Quais leads de Link Tree não fecharam?",
  "Como está o funil?",
  "Quais conversas estão mais recentes?",
  "Quais leads estão em negociação?",
];

const ERRO_GENERICO = "Não foi possível falar com o assistente agora. Tente novamente.";

export default function AssistentePage() {
  const [entries, setEntries] = useState<Entry[]>([]);
  const [threads, setThreads] = useState<ThreadSummary[]>([]);
  const [threadId, setThreadId] = useState<number | null>(null);
  const [input, setInput] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [busyAction, setBusyAction] = useState<number | null>(null);

  const proximoId = useRef(1);
  const fimDaLista = useRef<HTMLDivElement>(null);

  const novoId = () => {
    const id = proximoId.current;
    proximoId.current += 1;
    return id;
  };

  const carregarThreads = useCallback(async () => {
    try {
      setThreads(await assistantApi.threads());
    } catch {
      // A lista é acessória: falha aqui não impede a conversa.
    }
  }, []);

  useEffect(() => {
    void carregarThreads();
  }, [carregarThreads]);

  useEffect(() => {
    if (entries.length === 0 && !loading) return;
    fimDaLista.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [entries, loading]);

  const enviar = async (texto: string) => {
    const pergunta = texto.trim();
    if (!pergunta || loading) return;

    const entradaUsuario: Entry = {
      id: novoId(),
      role: "user",
      content: pergunta,
    };
    setEntries((prev) => [...prev, entradaUsuario]);
    setInput("");
    setError("");
    setLoading(true);

    try {
      const resposta = await assistantApi.chat(
        [{ role: "user", content: pergunta }],
        threadId ?? undefined,
      );
      setThreadId(resposta.thread_id);
      setEntries((prev) => [
        ...prev,
        {
          id: novoId(),
          role: "assistant",
          content: resposta.resposta,
          ferramentas: resposta.ferramentas,
          citacoes: resposta.citacoes,
          acao: resposta.acao_pendente,
          callId: resposta.call_ids[resposta.call_ids.length - 1] ?? null,
        },
      ]);
      void carregarThreads();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : ERRO_GENERICO);
      // Devolve a pergunta para o campo: nada foi respondido.
      setEntries((prev) => prev.filter((item) => item.id !== entradaUsuario.id));
      setInput(pergunta);
    } finally {
      setLoading(false);
    }
  };

  const abrirThread = async (id: number) => {
    if (loading || id === threadId) return;
    setError("");
    try {
      const turnos = await assistantApi.thread(id);
      setThreadId(id);
      setEntries(
        turnos.map((turno) => ({
          id: turno.id,
          role: turno.role,
          content: turno.content,
          ferramentas: turno.ferramentas,
          citacoes: turno.citacoes,
          callId: turno.call_id,
          voto: turno.rating === "up" || turno.rating === "down" ? turno.rating : null,
        })),
      );
    } catch (err) {
      setError(err instanceof ApiError ? err.message : ERRO_GENERICO);
    }
  };

  const apagarThread = async (id: number) => {
    try {
      await assistantApi.deleteThread(id);
      setThreads((prev) => prev.filter((thread) => thread.id !== id));
      if (id === threadId) {
        setThreadId(null);
        setEntries([]);
      }
    } catch (err) {
      setError(err instanceof ApiError ? err.message : ERRO_GENERICO);
    }
  };

  const avaliar = async (entryId: number, callId: number, rating: FeedbackRating) => {
    const anterior = entries.find((item) => item.id === entryId)?.voto ?? null;
    // Otimista: o botão marca na hora e volta se a API recusar.
    setEntries((prev) =>
      prev.map((item) => (item.id === entryId ? { ...item, voto: rating } : item)),
    );
    try {
      await sendFeedback(callId, rating);
    } catch (err) {
      setEntries((prev) =>
        prev.map((item) => (item.id === entryId ? { ...item, voto: anterior } : item)),
      );
      setError(err instanceof ApiError ? err.message : ERRO_GENERICO);
    }
  };

  const novaConversa = () => {
    setThreadId(null);
    setEntries([]);
    setError("");
    setInput("");
  };

  const resolverAcao = async (entryId: number, acao: ActionState, confirmar: boolean) => {
    setBusyAction(acao.acao_id);
    setError("");
    try {
      if (confirmar) {
        await assistantApi.confirmAction(acao.acao_id);
      } else {
        await assistantApi.cancelAction(acao.acao_id);
      }
      setEntries((prev) =>
        prev.map((item) =>
          item.id === entryId && item.acao
            ? {
                ...item,
                acao: {
                  ...item.acao,
                  resolvida: confirmar ? "confirmada" : "descartada",
                },
              }
            : item,
        ),
      );
    } catch (err) {
      setError(err instanceof ApiError ? err.message : ERRO_GENERICO);
    } finally {
      setBusyAction(null);
    }
  };

  return (
    <div className={styles.container}>
      <header className={styles.header}>
        <div>
          <h1 className={styles.title}>Assistente</h1>
          <p className={styles.subtitle}>
            Pergunte sobre seus leads, conversas e funil. As respostas vêm dos seus dados, com as
            ferramentas à vista.
          </p>
        </div>
        <button type="button" className={styles.newButton} onClick={novaConversa}>
          Nova conversa
        </button>
      </header>

      {error ? (
        <div className={styles.error} role="alert">
          <span>{error}</span>
          <button
            type="button"
            className={styles.errorClose}
            onClick={() => setError("")}
            aria-label="Fechar aviso"
          >
            ×
          </button>
        </div>
      ) : null}

      <div className={styles.columns}>
        <aside className={styles.threadPanel} aria-label="Conversas">
          <h2 className={styles.panelTitle}>Conversas</h2>
          {threads.length === 0 ? (
            <p className={styles.panelHint}>Nenhuma conversa ainda. Faça a primeira pergunta.</p>
          ) : (
            <ul className={styles.threadList}>
              {threads.map((thread) => (
                <li key={thread.id} className={styles.threadRow}>
                  <button
                    type="button"
                    className={`${styles.threadItem} ${
                      thread.id === threadId ? styles.threadItemActive : ""
                    }`}
                    onClick={() => void abrirThread(thread.id)}
                    aria-current={thread.id === threadId ? "true" : undefined}
                  >
                    <span className={styles.threadTitle}>{thread.titulo}</span>
                    <span className={styles.threadMeta}>
                      {thread.total} {thread.total === 1 ? "mensagem" : "mensagens"}
                    </span>
                  </button>
                  <button
                    type="button"
                    className={styles.threadDelete}
                    onClick={() => void apagarThread(thread.id)}
                    aria-label={`Apagar conversa ${thread.titulo}`}
                    title="Apagar conversa"
                  >
                    ×
                  </button>
                </li>
              ))}
            </ul>
          )}
        </aside>

        <section className={styles.chatPanel}>
          <div className={styles.messages} aria-live="polite">
            {entries.length === 0 && !loading ? (
              <div className={styles.empty}>
                <p className={styles.emptyTitle}>O que você quer saber sobre o seu CRM?</p>
                <div className={styles.suggestions}>
                  {SUGESTOES.map((sugestao) => (
                    <button
                      key={sugestao}
                      type="button"
                      className={styles.suggestion}
                      onClick={() => void enviar(sugestao)}
                    >
                      {sugestao}
                    </button>
                  ))}
                </div>
              </div>
            ) : null}

            {entries.map((entry) => {
              if (entry.role === "user") {
                return (
                  <div key={entry.id} className={styles.userRow}>
                    <p className={styles.userBubble}>{entry.content}</p>
                  </div>
                );
              }
              const acao = entry.acao;
              const callId = entry.callId;
              return (
                <div key={entry.id} className={styles.assistantRow}>
                  {entry.ferramentas && entry.ferramentas.length > 0 ? (
                    <ToolTraceList ferramentas={entry.ferramentas} />
                  ) : null}
                  <AssistantMessage content={entry.content} citacoes={entry.citacoes} />
                  {callId ? (
                    <div className={styles.feedback}>
                      <button
                        type="button"
                        className={`${styles.thumb} ${
                          entry.voto === "up" ? styles.thumbActive : ""
                        }`}
                        onClick={() => void avaliar(entry.id, callId, "up")}
                        aria-pressed={entry.voto === "up"}
                        aria-label="Resposta útil"
                        title="Resposta útil"
                      >
                        👍
                      </button>
                      <button
                        type="button"
                        className={`${styles.thumb} ${
                          entry.voto === "down" ? styles.thumbActive : ""
                        }`}
                        onClick={() => void avaliar(entry.id, callId, "down")}
                        aria-pressed={entry.voto === "down"}
                        aria-label="Resposta ruim"
                        title="Resposta ruim"
                      >
                        👎
                      </button>
                    </div>
                  ) : null}
                  {acao ? (
                    <ConfirmActionCard
                      acao={acao}
                      resolvida={acao.resolvida}
                      ocupado={busyAction === acao.acao_id}
                      onConfirm={() => void resolverAcao(entry.id, acao, true)}
                      onCancel={() => void resolverAcao(entry.id, acao, false)}
                    />
                  ) : null}
                </div>
              );
            })}

            {loading ? (
              <div className={styles.assistantRow}>
                <p className={styles.typing}>Consultando seus dados...</p>
              </div>
            ) : null}
            <div ref={fimDaLista} />
          </div>

          <form
            className={styles.composer}
            onSubmit={(event) => {
              event.preventDefault();
              void enviar(input);
            }}
          >
            <textarea
              className={styles.input}
              value={input}
              onChange={(event) => setInput(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "Enter" && !event.shiftKey) {
                  event.preventDefault();
                  void enviar(input);
                }
              }}
              placeholder="Ex.: quais leads de Link Tree não fecharam?"
              rows={2}
              maxLength={2000}
              disabled={loading}
              aria-label="Sua pergunta"
            />
            <button type="submit" className={styles.sendButton} disabled={loading || !input.trim()}>
              {loading ? "Enviando..." : "Perguntar"}
            </button>
          </form>
        </section>
      </div>
    </div>
  );
}
