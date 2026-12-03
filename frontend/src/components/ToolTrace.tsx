"use client";

import type { ToolTrace as ToolTraceItem } from "@/api/assistant";

import styles from "./ToolTrace.module.css";

/** Nome legível da ferramenta (o modelo vê o nome técnico). */
const ROTULOS: Record<string, string> = {
  buscar_leads: "Buscou leads",
  obter_lead: "Abriu a ficha do lead",
  listar_conversas: "Listou conversas",
  ler_conversa: "Leu a conversa",
  abrir_funil: "Analisou o funil",
  buscar_conhecimento: "Buscou na base",
  propor_alteracao_lead: "Propôs uma alteração",
};

export function ToolTrace({ ferramentas }: { ferramentas: ToolTraceItem[] }) {
  if (ferramentas.length === 0) return null;
  return (
    <details className={styles.trace}>
      <summary className={styles.summary}>
        Consultou {ferramentas.length} {ferramentas.length === 1 ? "ferramenta" : "ferramentas"}
      </summary>
      <ul className={styles.list}>
        {ferramentas.map((tool, index) => (
          <li
            key={`${tool.nome}-${index}`}
            className={`${styles.item} ${tool.ok ? "" : styles.failed}`}
          >
            <span className={styles.name}>{ROTULOS[tool.nome] ?? tool.nome}</span>
            <span className={styles.result}>{tool.resultado_resumo}</span>
            <span className={styles.time}>{tool.duracao_ms} ms</span>
          </li>
        ))}
      </ul>
    </details>
  );
}
