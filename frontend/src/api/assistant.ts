/**
 * Cliente da API do assistente conversacional.
 *
 * O histórico vive no SERVIDOR (thread): a tela manda só a pergunta nova e,
 * quando já existe conversa, o `thread_id`. A escrita nunca acontece no
 * chat: a resposta traz `acao_pendente` e a confirmação vai por endpoint
 * separado.
 */
import { request } from "./client";

export interface ChatTurn {
  role: "user" | "assistant";
  content: string;
}

export interface ToolTrace {
  nome: string;
  argumentos: Record<string, unknown>;
  resultado_resumo: string;
  duracao_ms: number;
  ok: boolean;
}

export interface Citation {
  lead_id: number;
  nome: string;
  tipo: "lead" | "conversa";
}

export interface PendingAction {
  acao_id: number;
  lead_id: number;
  antes: Record<string, unknown>;
  depois: Record<string, unknown>;
  expira_em: string;
}

export interface ChatResponse {
  resposta: string;
  ferramentas: ToolTrace[];
  citacoes: Citation[];
  call_ids: number[];
  thread_id: number;
  acao_pendente: PendingAction | null;
  modo: "hibrido" | "lexical";
}

export interface ThreadSummary {
  id: number;
  titulo: string;
  total: number;
  atualizado_em: string | null;
}

export interface StoredTurn {
  id: number;
  role: "user" | "assistant";
  content: string;
  ferramentas: ToolTrace[] | null;
  citacoes: Citation[] | null;
  call_id: number | null;
  /** Voto já dado (reidratado do backend); null = não avaliada. */
  rating: "up" | "down" | null;
  criado_em: string | null;
}

export interface ActionResponse {
  acao_id: number;
  status: "confirmada" | "descartada";
  lead_id: number;
  lead: Record<string, unknown> | null;
}

export const assistantApi = {
  chat: (mensagens: ChatTurn[], threadId?: number) =>
    request<ChatResponse>("/api/v1/assistant/chat", {
      method: "POST",
      body: JSON.stringify({
        mensagens,
        ...(threadId ? { thread_id: threadId } : {}),
      }),
    }),

  threads: () => request<ThreadSummary[]>("/api/v1/assistant/threads"),

  thread: (id: number) => request<StoredTurn[]>(`/api/v1/assistant/threads/${id}`),

  deleteThread: (id: number) =>
    request<void>(`/api/v1/assistant/threads/${id}`, { method: "DELETE" }),

  confirmAction: (id: number) =>
    request<ActionResponse>(`/api/v1/assistant/actions/${id}/confirm`, {
      method: "POST",
    }),

  cancelAction: (id: number) =>
    request<ActionResponse>(`/api/v1/assistant/actions/${id}/cancel`, {
      method: "POST",
    }),
};
