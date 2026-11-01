import { TriangleAlert } from "lucide-react";
import type { AgentKind } from "../api";

const KIND_LABEL: Record<AgentKind, string> = { strategy: "Strategy", swarm: "Swarm", llm: "LLM" };

export function KindBadge({ kind }: { kind: AgentKind }) {
  return <span className={`badge badge-${kind}`}>{KIND_LABEL[kind]}</span>;
}

/** Marks an agent whose run had engine errors or rejected orders. */
export function IssueBadge({ errors, rejections }: { errors: number; rejections: number }) {
  if (!errors && !rejections) return null;
  const parts = [
    errors ? `${errors} error${errors === 1 ? "" : "s"}` : "",
    rejections ? `${rejections} rejected` : "",
  ].filter(Boolean);
  const text = parts.join(", ");
  return (
    <span className="badge badge-warn" title={text}>
      <TriangleAlert size={12} aria-hidden="true" />
      {text}
    </span>
  );
}
