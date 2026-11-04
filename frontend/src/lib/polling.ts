/** How often live run pages and the runs list re-fetch. */
export const LIVE_REFRESH_MS = 60_000;

/** Delay until the next poll, given when the last one ran: never negative, never longer than `everyMs`. */
export function pollDelay(lastMs: number, nowMs: number, everyMs: number): number {
  const elapsed = nowMs - lastMs;
  if (!(elapsed >= 0)) return everyMs; // clock went backwards: start a fresh interval
  return Math.max(0, everyMs - elapsed);
}
