const STEPS = [1, 2, 2.5, 5, 10];

/**
 * Round axis ticks covering [min, max] (always including 0) with at most about `target` + 1 ticks,
 * e.g. (-0.38, 0) -> [-0.4, -0.3, -0.2, -0.1, 0].
 */
export function niceTicks(min: number, max: number, target = 6): number[] {
  const lo = Math.min(min, 0);
  const hi = Math.max(max, 0);
  if (!Number.isFinite(lo) || !Number.isFinite(hi) || hi - lo === 0) return [0];
  const raw = (hi - lo) / target;
  const magnitude = 10 ** Math.floor(Math.log10(raw));
  const step = (STEPS.find((s) => s * magnitude >= raw) ?? 10) * magnitude;
  const first = Math.floor(lo / step + 1e-9) * step;
  const ticks: number[] = [];
  for (let v = first; v <= hi + step * 1e-9; v += step) ticks.push(Number(v.toFixed(10)) || 0); // no -0
  if ((ticks[ticks.length - 1] ?? -Infinity) < hi - 1e-12) ticks.push(Number((first + ticks.length * step).toFixed(10)));
  return ticks;
}

/** Lowest and highest numeric value across the given keys of chart rows. */
export function valueRange(rows: Record<string, number | null>[], keys: string[]): [number, number] {
  let lo = Infinity;
  let hi = -Infinity;
  for (const row of rows) {
    for (const k of keys) {
      const v = row[k];
      if (typeof v === "number") {
        if (v < lo) lo = v;
        if (v > hi) hi = v;
      }
    }
  }
  return lo <= hi ? [lo, hi] : [0, 0];
}
