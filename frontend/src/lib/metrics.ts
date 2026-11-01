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
}

export const METRIC_COLUMNS: MetricColumn[] = [
  { key: "total_return", label: "Return", help: "Total return over the run", format: (m) => fmtPct(m.total_return), bestFirst: "desc", signed: true },
  { key: "cagr", label: "CAGR", help: "Compound annual growth rate", format: (m) => fmtPct(m.cagr), bestFirst: "desc", signed: true },
  { key: "sharpe", label: "Sharpe", help: "Annualised Sharpe ratio", format: (m) => fmtNum(m.sharpe), bestFirst: "desc" },
  { key: "sortino", label: "Sortino", help: "Annualised Sortino ratio", format: (m) => fmtNum(m.sortino), bestFirst: "desc" },
  { key: "max_drawdown", label: "Max DD", help: "Largest peak-to-trough loss", format: (m) => fmtDrawdown(m.max_drawdown), bestFirst: "asc" },
  { key: "volatility", label: "Volatility", help: "Annualised volatility of returns", format: (m) => fmtPct(m.volatility, { sign: false }), bestFirst: "asc" },
  { key: "win_rate", label: "Win rate", help: "Share of round trips that made money", format: (m) => fmtPct(m.win_rate, { sign: false }), bestFirst: "desc" },
  { key: "exposure", label: "Exposure", help: "Average share of equity invested", format: (m) => fmtPct(m.exposure, { sign: false }), bestFirst: "desc" },
  { key: "n_trades", label: "Trades", help: "Number of fills", format: (m) => fmtInt(m.n_trades), bestFirst: "asc" },
  { key: "total_fees", label: "Fees", help: "Total fees paid", format: (m) => fmtMoney(m.total_fees), bestFirst: "asc" },
  { key: "final_equity", label: "Final equity", help: "Equity at the end of the run", format: (m) => fmtMoney(m.final_equity), bestFirst: "desc" },
];
