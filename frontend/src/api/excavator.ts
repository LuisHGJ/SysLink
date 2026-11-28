/**
 * Cliente da API do Escavador — busca de leads via IA.
 */
import { authHeaders, handleUnauthorized } from "./auth";
import type { Dificuldade, LeadCreate, Produto } from "./types";

const API_BASE = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

// ── Normalização para os enums do CRM ─────────────────────────────
// Espelho de `_normalize_produto`/`_normalize_dificuldade` do backend:
// a classificação da IA pode voltar fora do enum (o prompt antigo pedia
// "página de venda" em vez de "Página de vendas") e, sem esta checagem,
// o POST /leads devolve 422 "valor não permitido". Também cobre cards
// excavados ANTES da correção, que guardam o valor velho no estado da
// página. Chave de comparação: minúsculo e sem acento.
const PRODUTO_VARIANTS: Record<string, Produto> = {
  portfolio: "Portfólio",
  "pagina de venda": "Página de vendas",
  "pagina de vendas": "Página de vendas",
  sistema: "Sistema",
  "link tree": "Link Tree",
  linktree: "Link Tree",
};

const DIFICULDADE_VARIANTS: Record<string, Dificuldade> = {
  facil: "Fácil",
  medio: "Médio",
  media: "Médio",
  dificil: "Difícil",
};

function slug(value: string): string {
  // NFKD separa o acento do caractere base; os marcos combinantes
  // (U+0300 em diante) são descartados pelo filtro de código.
  return Array.from(value.normalize("NFKD"))
    .filter((ch) => ch.charCodeAt(0) < 0x300)
    .join("")
    .trim()
    .toLowerCase();
}

function toProduto(value: string): Produto {
  return PRODUTO_VARIANTS[slug(value)] ?? "Portfólio";
}

function toDificuldade(value: string): Dificuldade {
  return DIFICULDADE_VARIANTS[slug(value)] ?? "Médio";
}

export interface ExcavatedLead {
  instagram: string;
  nome: string;
  empresa: string | null;
  contato: string | null;
  produto: string;
  dificuldade: string;
  confianca: number;
  // Dados reais da fonte (Apify e/ou Tavily)
  seguidores: number;
  bio: string;
  categoria: string;
  verificado: boolean;
  negocio: boolean;
  url: string;
}

/** Cota diária de perfis escavados do usuário autenticado. */
export interface QuotaInfo {
  ativa: boolean;
  limite: number;
  usado: number;
  restante: number;
  /** Próxima meia-noite BRT em ISO 8601 (null quando a cota está desativada). */
  renova_em: string | null;
}

export interface ExcavateResponse {
  resultados: ExcavatedLead[];
  cota: QuotaInfo;
}

/** Consulta a cota do dia — usada ao abrir a tela e após erros. */
export async function fetchQuota(): Promise<QuotaInfo> {
  const res = await fetch(`${API_BASE}/api/v1/excavate/quota`, {
    headers: { ...authHeaders() },
  });
  if (!res.ok) {
    if (res.status === 401) handleUnauthorized();
    const body = await res.json().catch(() => ({}));
    throw new Error(body.detail ?? `Erro ao consultar a cota: ${res.status}`);
  }
  return (await res.json()) as QuotaInfo;
}

export async function excavate(nicho: string, quantidade = 30): Promise<ExcavateResponse> {
  const res = await fetch(`${API_BASE}/api/v1/excavate`, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...authHeaders() },
    body: JSON.stringify({ nicho, quantidade }),
  });

  if (!res.ok) {
    if (res.status === 401) handleUnauthorized();
    const body = await res.json().catch(() => ({}));
    throw new Error(body.detail ?? `Erro ao escavar: ${res.status}`);
  }

  return (await res.json()) as ExcavateResponse;
}

/** Converte resultado escavado para formato aceito pela API de leads. */
export function toLeadCreate(excavated: ExcavatedLead): LeadCreate {
  return {
    nome: excavated.nome,
    empresa: excavated.empresa,
    contato: excavated.contato,
    instagram: excavated.instagram,
    produto: toProduto(excavated.produto),
    dificuldade: toDificuldade(excavated.dificuldade),
    status: "Não contatado",
    motivo_perda: null,
    ultimo_contato: null,
    arquivos: [],
  };
}
