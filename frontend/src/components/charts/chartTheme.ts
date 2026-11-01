// Shared Recharts props: hairline, recessive grid and axes; no animation (series are large).
export const AXIS = {
  stroke: "var(--baseline)",
  tickLine: false,
  tick: { fill: "var(--text-muted)", fontSize: 11 },
} as const;

export const GRID = {
  stroke: "var(--grid)",
  strokeWidth: 1,
  vertical: false,
} as const;

export const CURSOR = { stroke: "var(--text-muted)", strokeWidth: 1 } as const;

export const MARGIN = { top: 8, right: 12, bottom: 0, left: 0 } as const;
