// Plain-English summaries of a run, and the order live sessions are listed in. Pure functions.
import type { LiveInfo, Metrics } from "../api";
import { fmtPct } from "./format";
import { liveState, type LiveState } from "./live";

type Named = { name: string; label?: string; metrics: Metrics };

/** True once an agent has made at least one trade. An agent that never traded still holds its starting cash. */
export function hasTraded(m: Metrics): boolean {
  return (m.n_trades ?? 0) > 0;
}

/** The agent with the highest total return among those that have traded; undefined if none has. */
export function leader<T extends Named>(agents: readonly T[]): T | undefined {
  let top: T | undefined;
  for (const a of agents) {
    if (!hasTraded(a.metrics) || a.metrics.total_return == null) continue;
    if (!top || a.metrics.total_return > (top.metrics.total_return ?? -Infinity)) top = a;
  }
  return top;
}

/** One sentence on who leads and by how much: "Dual momentum leads at −4.3%, 28.1 pts ahead of the benchmark." */
export function runVerdict(agents: readonly Named[], benchmark: Metrics | null): string {
  if (!agents.length) return "No agents in this run yet.";
  const top = leader(agents);
  if (!top) return "No agent has traded yet.";
  const ret = top.metrics.total_return ?? 0;
  const head = `${top.label ?? top.name} leads at ${fmtPct(ret)}`;
  const bench = benchmark?.total_return;
  if (bench == null) return `${head}.`;
  const pts = Math.round((ret - bench) * 1000) / 10; // percentage points, one decimal
  if (pts === 0) return `${head}, level with the benchmark.`;
  return `${head}, ${Math.abs(pts).toFixed(1)} pts ${pts > 0 ? "ahead of" : "behind"} the benchmark.`;
}

const ATTENTION: Record<LiveState, number> = { error: 0, stale: 1, running: 2, waiting: 2, unknown: 3 };

/** Live sessions that need a look (errors, then stale ones) first; otherwise the existing order. */
export function byAttention<T extends { live?: LiveInfo | null }>(runs: readonly T[], now: number): T[] {
  return runs
    .map((run, i) => ({ run, i, rank: ATTENTION[liveState(run.live ?? null, now)] }))
    .sort((a, b) => a.rank - b.rank || a.i - b.i)
    .map((x) => x.run);
}
