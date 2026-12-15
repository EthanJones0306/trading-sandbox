import type { MetricKey, Metrics } from "../api";
import { fmtDrawdown, fmtInt, fmtMoney, fmtNum, fmtPct } from "./format";

export interface MetricColumn {
  key: MetricKey;
  label: string;
  /** Short help shown as the column header's title. */
  help: string;
  format: (m: Metrics) => string;
  /** The direction that ranks best first when the column is first sorted. */
  bestFirst: "asc" | "desc";
  /** Colour the value by its sign (returns). */
  signed?: boolean;
  /** Shown by default; the others appear with "Show all columns". */
  core?: boolean;
}

export const METRIC_COLUMNS: MetricColumn[] = [
  { key: "total_return", core: true, label: "Return", help: "Total return over the run", format: (m) => fmtPct(m.total_return), bestFirst: "desc", signed: true },
  { key: "cagr", label: "CAGR", help: "Compound annual growth rate", format: (m) => fmtPct(m.cagr), bestFirst: "desc", signed: true },
  { key: "sharpe", core: true, label: "Sharpe", help: "Annualised Sharpe ratio", format: (m) => fmtNum(m.sharpe), bestFirst: "desc" },
  { key: "sortino", label: "Sortino", help: "Annualised Sortino ratio", format: (m) => fmtNum(m.sortino), bestFirst: "desc" },
  { key: "max_drawdown", core: true, label: "Max DD", help: "Largest peak-to-trough loss", format: (m) => fmtDrawdown(m.max_drawdown), bestFirst: "asc" },
  { key: "volatility", label: "Volatility", help: "Annualised volatility of returns", format: (m) => fmtPct(m.volatility, { sign: false }), bestFirst: "asc" },
  { key: "win_rate", label: "Win rate", help: "Share of round trips that made money", format: (m) => fmtPct(m.win_rate, { sign: false }), bestFirst: "desc" },
  { key: "exposure", label: "Exposure", help: "Average share of equity invested", format: (m) => fmtPct(m.exposure, { sign: false }), bestFirst: "desc" },
  { key: "n_trades", core: true, label: "Trades", help: "Number of fills", format: (m) => fmtInt(m.n_trades), bestFirst: "asc" },
  { key: "total_fees", label: "Fees", help: "Total fees paid", format: (m) => fmtMoney(m.total_fees), bestFirst: "asc" },
  { key: "final_equity", core: true, label: "Final equity", help: "Equity at the end of the run", format: (m) => fmtMoney(m.final_equity), bestFirst: "desc" },
];

/** Below this span, yearly figures (CAGR, Sharpe, Sortino, Calmar) are extrapolations of noise:
 * a 4-hour run can show a CAGR in the billions of percent. They are hidden until a run covers it. */
export const MIN_ANNUALISE_DAYS = 30;
const DAY_MS = 86_400_000;
const ANNUALISED = ["cagr", "sharpe", "sortino", "calmar"] as const;

export function tooShortToAnnualise(start: number | null | undefined, end: number | null | undefined): boolean {
  return start == null || end == null || end - start < MIN_ANNUALISE_DAYS * DAY_MS;
}

export function withoutAnnualised(m: Metrics): Metrics {
  const out = { ...m };
  for (const key of ANNUALISED) out[key] = null;
  return out;
}

/** A run summary with yearly figures blanked when the run is shorter than MIN_ANNUALISE_DAYS. */
export function maskShortRun<T extends { start_time: number | null; end_time: number | null; benchmark: Metrics | null; agents: { metrics: Metrics }[] }>(run: T): T {
  if (!tooShortToAnnualise(run.start_time, run.end_time)) return run;
  return {
    ...run,
    benchmark: run.benchmark ? withoutAnnualised(run.benchmark) : run.benchmark,
    agents: run.agents.map((a) => ({ ...a, metrics: withoutAnnualised(a.metrics) })),
  };
}

/** The same for one agent's detail, judged by the span of its equity curve. */
export function maskShortAgent<T extends { metrics: Metrics; equity_curve: [number, number][] }>(agent: T): T {
  const curve = agent.equity_curve;
  const short = tooShortToAnnualise(curve[0]?.[0], curve[curve.length - 1]?.[0]);
  return short ? { ...agent, metrics: withoutAnnualised(agent.metrics) } : agent;
}
