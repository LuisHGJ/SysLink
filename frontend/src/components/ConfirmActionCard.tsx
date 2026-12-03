"use client";

import type { PendingAction } from "@/api/assistant";

import styles from "./ConfirmActionCard.module.css";

const CAMPOS: Record<string, string> = {
  status: "Status",
  motivo_perda: "Motivo da perda",
  ultimo_contato: "Último contato",
};

function valor(valor: unknown): string {
  if (valor === null || valor === undefined || valor === "") return "(vazio)";
  return String(valor);
}

/** Cartão de confirmação: nada é alterado enquanto o usuário não clicar. */
export function ConfirmActionCard({
  acao,
  resolvida,
  ocupado,
  onConfirm,
  onCancel,
}: {
  acao: PendingAction;
  resolvida?: "confirmada" | "descartada";
  ocupado: boolean;
  onConfirm: () => void;
  onCancel: () => void;
}) {
  return (
    <section className={styles.card} aria-label="Confirmar alteração no lead">
      <header className={styles.header}>
        <span className={styles.title}>Alteração proposta</span>
        {resolvida ? (
          <span className={styles.done}>
            {resolvida === "confirmada" ? "Aplicada" : "Descartada"}
          </span>
        ) : (
          <span className={styles.pending}>Aguardando sua confirmação</span>
        )}
      </header>

      <table className={styles.table}>
        <thead>
          <tr>
            <th scope="col">Campo</th>
            <th scope="col">Antes</th>
            <th scope="col">Depois</th>
          </tr>
        </thead>
        <tbody>
          {Object.keys(acao.depois).map((campo) => (
            <tr key={campo}>
              <th scope="row">{CAMPOS[campo] ?? campo}</th>
              <td className={styles.before}>{valor(acao.antes[campo])}</td>
              <td className={styles.after}>{valor(acao.depois[campo])}</td>
            </tr>
          ))}
        </tbody>
      </table>

      {resolvida ? null : (
        <div className={styles.actions}>
          <button type="button" className={styles.confirm} onClick={onConfirm} disabled={ocupado}>
            {ocupado ? "Aplicando..." : "Confirmar"}
          </button>
          <button type="button" className={styles.cancel} onClick={onCancel} disabled={ocupado}>
            Descartar
          </button>
        </div>
      )}
    </section>
  );
}
