"use client";

import type { Citation } from "@/api/assistant";
import Link from "next/link";

import styles from "./AssistantMessage.module.css";

/**
 * Negrito inline (`**texto**`) — o modelo formata assim e os asteriscos
 * apareciam crus. Sem HTML cru: vira elemento React, não `dangerouslySetInnerHTML`.
 */
function Inline({ texto }: { texto: string }) {
  return (
    <>
      {texto
        .split(/(\*\*[^*]+\*\*)/g)
        .map((parte) =>
          parte.startsWith("**") && parte.endsWith("**") ? (
            <strong key={parte}>{parte.slice(2, -2)}</strong>
          ) : (
            parte
          ),
        )}
    </>
  );
}

/** Renderiza a resposta em parágrafos e listas simples, sem HTML cru. */
function Blocks({ content }: { content: string }) {
  const blocos = content.split(/\n{2,}/).filter((bloco) => bloco.trim());
  return (
    <>
      {blocos.map((bloco, index) => {
        const linhas = bloco.split("\n").filter((linha) => linha.trim());
        const ehLista = linhas.every((linha) => /^[-*•]\s+/.test(linha.trim()));
        // Bloco é chave estável: o conteúdo não muda depois de renderizado.
        const chave = `${index}-${bloco.slice(0, 24)}`;
        if (ehLista) {
          return (
            <ul key={chave} className={styles.list}>
              {linhas.map((linha) => (
                <li key={linha}>
                  <Inline texto={linha.replace(/^[-*•]\s+/, "")} />
                </li>
              ))}
            </ul>
          );
        }
        return (
          <p key={chave} className={styles.paragraph}>
            <Inline texto={bloco} />
          </p>
        );
      })}
    </>
  );
}

export function AssistantMessage({
  content,
  citacoes,
}: {
  content: string;
  citacoes?: Citation[] | null;
}) {
  return (
    <div className={styles.wrapper}>
      <Blocks content={content} />
      {citacoes && citacoes.length > 0 ? (
        <div className={styles.citations} aria-label="Leads citados">
          {citacoes.map((citacao) => (
            <Link
              key={`${citacao.lead_id}-${citacao.tipo}`}
              href={`/abordagem?lead=${citacao.lead_id}`}
              className={styles.chip}
              title={
                citacao.tipo === "conversa" ? "Abrir a conversa com este lead" : "Abrir este lead"
              }
            >
              {citacao.nome}
            </Link>
          ))}
        </div>
      ) : null}
    </div>
  );
}
