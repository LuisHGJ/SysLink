/**
 * Cliente da API de mensagens de abordagem — copiloto de vendas.
 *
 * O histórico fica no estado da tela (não é persistido): cada envio
 * manda a conversa inteira e o backend responde com a próxima mensagem
 * do vendedor. `leadId` (vindo do botão da tabela de leads) faz a API
 * injetar a ficha do lead no prompt.
 */
import { authHeaders, handleUnauthorized } from "./auth";

const API_BASE = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

/** Troca da conversa: `cliente` = o que o lead disse, `vendedor` = o que foi enviado. */
export interface ChatMessage {
  autor: "cliente" | "vendedor";
  texto: string;
}

/** Sugestão da IA: raciocínio (só para o vendedor) + mensagem a copiar. */
export interface ReplyResponse {
  raciocinio: string;
  mensagem: string;
  /** Id da chamada em `ai_calls` — o 👍/👎 usa para avaliar ESTA resposta. */
  call_id: number | null;
}

export type FeedbackRating = "up" | "down";

/** Avalia uma resposta do copiloto (reenviar troca o voto). */
export async function sendFeedback(aiCallId: number, rating: FeedbackRating): Promise<void> {
  const res = await fetch(`${API_BASE}/api/v1/llmops/feedback`, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...authHeaders() },
    body: JSON.stringify({ ai_call_id: aiCallId, rating }),
  });

  if (!res.ok) {
    if (res.status === 401) handleUnauthorized();
    const body = await res.json().catch(() => ({}));
    throw new Error(body.detail ?? `Erro ao registrar a avaliação: ${res.status}`);
  }
}

export async function generateReply(
  mensagens: ChatMessage[],
  leadId?: number,
): Promise<ReplyResponse> {
  const res = await fetch(`${API_BASE}/api/v1/messages/reply`, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...authHeaders() },
    body: JSON.stringify({
      mensagens,
      ...(leadId ? { lead_id: leadId } : {}),
    }),
  });

  if (!res.ok) {
    if (res.status === 401) handleUnauthorized();
    const body = await res.json().catch(() => ({}));
    throw new Error(body.detail ?? `Erro ao gerar a resposta: ${res.status}`);
  }

  return (await res.json()) as ReplyResponse;
}
