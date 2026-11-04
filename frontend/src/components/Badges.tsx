import { TriangleAlert } from "lucide-react";
import type { AgentKind } from "../api";
import { LIVE_STATE_LABEL, type LiveState } from "../lib/live";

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

const LIVE_STATE_HINT: Record<LiveState, string> = {
  running: "The live runner is processing bars",
  waiting: "Waiting for the first bar to close",
  error: "The live runner reported an error",
  stale: "No recent update: the live runner has probably stopped",
  unknown: "Status not reported",
};

/** "LIVE" plus the session's status, for live runs. */
export function LiveBadge({ state }: { state: LiveState }) {
  return (
    <span className="live-badges">
      <span className={`badge badge-live${state === "running" ? " pulse" : ""}`}>
        <span className="live-dot" aria-hidden="true" />
        Live
      </span>
      <span className={`badge badge-state badge-state-${state}`} title={LIVE_STATE_HINT[state]}>
        {LIVE_STATE_LABEL[state]}
      </span>
    </span>
  );
}
