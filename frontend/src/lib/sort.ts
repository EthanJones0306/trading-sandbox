export type SortDir = "asc" | "desc";

/**
 * A stable sort by a numeric accessor. Missing values (null/undefined/NaN) always go last,
 * whichever the direction, so a column of mostly-missing values never hides the real ones.
 */
export function sortBy<T>(rows: readonly T[], value: (row: T) => number | null | undefined, dir: SortDir): T[] {
  const sign = dir === "asc" ? 1 : -1;
  return rows
    .map((row, i) => ({ row, i, v: value(row) }))
    .sort((a, b) => {
      const am = typeof a.v !== "number" || Number.isNaN(a.v);
      const bm = typeof b.v !== "number" || Number.isNaN(b.v);
      if (am || bm) return am === bm ? a.i - b.i : am ? 1 : -1;
      return (a.v as number) === (b.v as number) ? a.i - b.i : sign * ((a.v as number) - (b.v as number));
    })
    .map((x) => x.row);
}
