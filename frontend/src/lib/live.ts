// Live sessions: detection, status (including "stale") and relative times. Pure functions.
import type { LiveInfo, RunHeader } from "../api";

export type LiveState = "running" | "waiting" | "error" | "stale" | "unknown";

const MINUTE = 60_000;
const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;
const UNIT_MS: Record<string, number> = { s: 1000, m: MINUTE, h: HOUR, d: DAY, w: 7 * DAY, M: 30 * DAY };

/** A candle interval ("15m", "1h", "4h", "1d", "1w", "1M") in ms, or null if it isn't one. */
export function intervalMs(interval: string | null | undefined): number | null {
  const match = /^(\d+)\s*([smhdwM])$/.exec(interval?.trim() ?? "");
  if (!match) return null;
  const n = Number(match[1]);
  const unit = UNIT_MS[match[2] ?? ""];
  return n > 0 && unit ? n * unit : null;
}

/** A results file from a live session: it carries a `live` block, or was written by `sandbox live`. */
export function isLiveRun(run: Pick<RunHeader, "id" | "run" | "live">): boolean {
  if (run.live) return true;
  if (run.run) return run.run.command === "live";
  return run.id.startsWith("live-"); // a file without run info: fall back to the naming convention
}

/** The interval of a live session, from its status block or the run info. */
export function liveInterval(run: Pick<RunHeader, "run" | "live">): string | null {
  return run.live?.interval ?? run.run?.interval ?? null;
}

/** How long without an update before a session counts as stopped: two bars plus five minutes. */
export function staleAfterMs(interval: string | null | undefined): number {
  return 2 * (intervalMs(interval) ?? HOUR) + 5 * MINUTE;
}

/**
 * True when the runner has not touched the session for longer than `staleAfterMs` and its next bar
 * is more than a bar (plus five minutes) overdue. Sessions only write when something happens, so a
 * stock session waiting out a weekend or holiday for its next daily bar is quiet, not stopped.
 */
export function isStale(live: Pick<LiveInfo, "updated_at" | "interval" | "next_bar_due">, now: number): boolean {
  if (typeof live.updated_at !== "number") return false;
  if (now - live.updated_at <= staleAfterMs(live.interval)) return false;
  if (typeof live.next_bar_due !== "number") return true;
  return now > live.next_bar_due + (intervalMs(live.interval) ?? HOUR) + 5 * MINUTE;
}

/** The status to show. "stale" wins over running/waiting: the file says running, but nothing is running it. */
export function liveState(live: LiveInfo | null | undefined, now: number): LiveState {
  if (!live) return "unknown";
  if (live.status === "error") return "error";
  if (isStale(live, now)) return "stale";
  if (live.status === "running" || live.status === "waiting") return live.status;
  return "unknown";
}

export const LIVE_STATE_LABEL: Record<LiveState, string> = {
  running: "Running",
  waiting: "Waiting",
  error: "Error",
  stale: "Stale",
  unknown: "Unknown",
};

/** Sorts live runs first, keeping the existing (newest-first) order within each group. */
export function liveFirst<T extends Pick<RunHeader, "id" | "run" | "live">>(runs: readonly T[]): T[] {
  return [...runs.filter(isLiveRun), ...runs.filter((r) => !isLiveRun(r))];
}

/** A span as one or two units: "45 s", "12 min", "3 h 5 min", "2 d 4 h". */
export function fmtSpan(ms: number): string {
  const abs = Math.abs(ms);
  if (abs < MINUTE) return `${Math.max(0, Math.floor(abs / 1000))} s`;
  if (abs < HOUR) return `${Math.floor(abs / MINUTE)} min`;
  if (abs < DAY) {
    const h = Math.floor(abs / HOUR);
    const m = Math.floor((abs % HOUR) / MINUTE);
    return m ? `${h} h ${m} min` : `${h} h`;
  }
  const d = Math.floor(abs / DAY);
  const h = Math.floor((abs % DAY) / HOUR);
  return h ? `${d} d ${h} h` : `${d} d`;
}

/** A time relative to now: "in 12 min", "3 h 5 min ago", "just now" (within 5 s); "—" when missing. */
export function fmtRelative(ms: number | null | undefined, now: number): string {
  if (typeof ms !== "number" || !Number.isFinite(ms)) return "—";
  const diff = ms - now;
  if (Math.abs(diff) < 5000) return "just now";
  return diff > 0 ? `in ${fmtSpan(diff)}` : `${fmtSpan(diff)} ago`;
}

/** The next-bar countdown: "in 12 min", or "due now" / "overdue by 3 min" once the bar should have closed. */
export function fmtCountdown(due: number | null | undefined, now: number): string {
  if (typeof due !== "number" || !Number.isFinite(due)) return "—";
  const diff = due - now;
  if (diff > 0) return diff < 1000 ? "due now" : `in ${fmtSpan(diff)}`;
  // The runner waits a little after the close for the exchange to publish the bar.
  if (-diff < 2 * MINUTE) return "due now";
  return `overdue by ${fmtSpan(diff)}`;
}
