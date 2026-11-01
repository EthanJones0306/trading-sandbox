// Pure transforms on [time, value] curves for the charts.
import type { Allocation, Curve } from "../api";

/** Equity as a fraction of its first value minus one: % return from the start. */
export function toReturns(curve: Curve): Curve {
  const base = curve[0]?.[1];
  if (base === undefined || !(base > 0)) return [];
  return curve.map(([t, v]) => [t, v / base - 1]);
}

/** Drawdown from the running peak at each point: 0 at a new high, -0.25 when 25% below it. */
export function toDrawdowns(curve: Curve): Curve {
  let peak = -Infinity;
  return curve.map(([t, v]) => {
    peak = Math.max(peak, v);
    return [t, peak > 0 ? v / peak - 1 : 0];
  });
}

/** `n` evenly spaced times from start to end, both included. */
export function makeGrid(start: number, end: number, n: number): number[] {
  if (n < 2 || end <= start) return [start];
  const step = (end - start) / (n - 1);
  return Array.from({ length: n }, (_, i) => (i === n - 1 ? end : start + i * step));
}

/**
 * Values of a curve at each grid time.
 * - "last": the latest point at or before the grid time (a held value).
 * - "min": the lowest point since the previous grid time, so troughs survive resampling;
 *   when no point falls in that span, the held value.
 * Grid times before the curve starts are null.
 */
export function resample(curve: Curve, grid: number[], mode: "last" | "min"): (number | null)[] {
  const out: (number | null)[] = [];
  let i = 0;
  let held: number | null = null;
  for (const g of grid) {
    let lowest: number | null = null;
    while (i < curve.length && (curve[i]?.[0] ?? Infinity) <= g) {
      const v = (curve[i] as [number, number])[1];
      lowest = lowest === null ? v : Math.min(lowest, v);
      held = v;
      i++;
    }
    out.push(mode === "min" && lowest !== null ? lowest : held);
  }
  return out;
}

export type ChartRow = { t: number } & Record<string, number | null>;

/** Rows for a multi-series chart: one per grid time, one column per series key. */
export function toRows(grid: number[], series: { key: string; values: (number | null)[] }[]): ChartRow[] {
  return grid.map((t, i) => {
    const row: ChartRow = { t };
    for (const s of series) row[s.key] = s.values[i] ?? null;
    return row;
  });
}

/** Earliest and latest time across curves, or null when all are empty. */
export function timeExtent(curves: Curve[]): [number, number] | null {
  let lo = Infinity;
  let hi = -Infinity;
  for (const c of curves) {
    const first = c[0];
    const last = c[c.length - 1];
    if (first) lo = Math.min(lo, first[0]);
    if (last) hi = Math.max(hi, last[0]);
  }
  return lo <= hi ? [lo, hi] : null;
}

/** Keys in order of first appearance across a list of share maps, with `preferred` first. */
export function orderedKeys(maps: Record<string, number>[], preferred: string[] = []): string[] {
  const seen = new Set<string>();
  const keys: string[] = [];
  const add = (k: string) => {
    if (!seen.has(k)) {
      seen.add(k);
      keys.push(k);
    }
  };
  preferred.forEach(add);
  for (const m of maps) Object.keys(m).forEach(add);
  return keys.filter((k) => maps.some((m) => (m[k] ?? 0) !== 0));
}

/**
 * Step rows for shares held until the next change, e.g. a swarm's allocations.
 * Missing keys are 0. A final row at `endTime` repeats the last shares so the last step
 * reaches the end of the run.
 */
export function stepRows(allocations: Allocation[], keys: string[], endTime?: number | null): ChartRow[] {
  const rows: ChartRow[] = allocations.map(({ time, allocation }) => {
    const row: ChartRow = { t: time };
    for (const k of keys) row[k] = allocation[k] ?? 0;
    return row;
  });
  const last = rows[rows.length - 1];
  if (last && typeof endTime === "number" && endTime > last.t) rows.push({ ...last, t: endTime });
  return rows;
}

export const OTHER = "Other";

/**
 * At most `max` keys: when there are more, the (max - 1) with the largest average share stay
 * and the rest are summed into "Other" (the palette has no 9th colour).
 */
export function foldShares(allocations: Allocation[], keys: string[], max: number): { keys: string[]; allocations: Allocation[] } {
  if (keys.length <= max) return { keys, allocations };
  const mean = (k: string) => allocations.reduce((sum, a) => sum + (a.allocation[k] ?? 0), 0);
  const kept = [...keys].sort((a, b) => mean(b) - mean(a)).slice(0, max - 1);
  const keep = new Set(kept);
  const ordered = keys.filter((k) => keep.has(k));
  return {
    keys: [...ordered, OTHER],
    allocations: allocations.map(({ time, allocation }) => {
      const folded: Record<string, number> = { [OTHER]: 0 };
      for (const [k, v] of Object.entries(allocation)) {
        if (keep.has(k)) folded[k] = v;
        else folded[OTHER] = (folded[OTHER] ?? 0) + v;
      }
      return { time, allocation: folded };
    }),
  };
}

export const CASH = "Cash";

/** Adds the uninvested remainder (1 − sum of shares, floored at 0) to each allocation as "Cash". */
export function withCash(allocations: Allocation[]): Allocation[] {
  return allocations.map(({ time, allocation }) => {
    const invested = Object.values(allocation).reduce((sum, w) => sum + w, 0);
    return { time, allocation: { ...allocation, [CASH]: Math.max(0, 1 - invested) } };
  });
}
