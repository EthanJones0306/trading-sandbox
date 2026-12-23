import { maskShortAgent, maskShortRun } from "./lib/metrics";
import type { Analyst } from "./lib/research";
// Typed client for the read-only sandbox API (sandbox/server.py).

/** [time (ms epoch, bar open), equity] pairs, in time order. */
export type Curve = [number, number][];

export interface Metrics {
  total_return: number | null;
  cagr: number | null;
  volatility: number | null;
  sharpe: number | null;
  sortino: number | null;
  /** Positive fraction: 0.25 means a 25% peak-to-trough loss. */
  max_drawdown: number | null;
  calmar: number | null;
  n_trades: number | null;
  n_round_trips: number | null;
  win_rate: number | null;
  total_fees: number | null;
  final_equity: number | null;
  exposure: number | null;
}

export type MetricKey = keyof Metrics;

export interface CostModel {
  fee_bps: number;
  slippage_bps: number;
  maintenance_rate: number;
}

export interface RunInfo {
  created_at: string;
  command: string;
  interval: string;
  agents: string[];
  swarm_specialists: string[] | null;
  llm_provider?: string | null; // missing in files from before providers existed
  llm_model: string | null;
  llm_effort: string | null;
}

export type LiveStatus = "waiting" | "running" | "error";

/** Status block of a live session (`results/live-<name>.json`), written by `python -m sandbox live run`. */
export interface LiveInfo {
  name: string;
  status: LiveStatus | string;
  /** All times are ms since the epoch. */
  started_at: number | null;
  interval: string | null;
  last_bar_time: number | null;
  next_bar_due: number | null;
  updated_at: number | null;
  bars_processed: number | null;
  latest_prices: Record<string, number> | null;
  message: string | null;
  issues: string[] | null;
}

export interface RunHeader {
  id: string;
  /** Plain-English title and one-line description (sandbox/names.py). */
  title: string;
  description: string | null;
  file_size: number;
  modified: string;
  symbols: string[] | null;
  start_time: number | null;
  end_time: number | null;
  n_bars: number | null;
  starting_cash: number | null;
  cost: CostModel | null;
  run: RunInfo | null;
  /** Present (non-null) for live sessions only. */
  live?: LiveInfo | null;
  n_agents: number;
  benchmark_return: number | null;
  benchmark_symbol?: string | null; // e.g. "SPY"; null/absent = equal-weight hold of all symbols
  /** The agent with the highest equity among those that have traded (any agent if none has). */
  best: { name: string; label: string; total_return: number | null; n_trades?: number | null } | null;
}

export type AgentKind = "strategy" | "swarm" | "llm";

export interface Policy {
  every: number;
  max_annual_turnover: number | null;
  rebalances: number;
  skipped_for_turnover: number;
}

export interface Overlay {
  type: string;
  [key: string]: unknown;
}

/** LLM usage counters, shared by LLM agents and LLM swarm allocators (any provider). */
export interface LlmUsage {
  provider?: string; // absent for Claude (anthropic)
  model: string;
  effort: string | null;
  api_calls: number;
  cache_hits: number;
  input_tokens: number;
  output_tokens: number;
  est_cost_usd: number | null;
  served_by: Record<string, number>;
  disabled: string | null;
  issues: string[];
  // Present when a fallback chain was used: the backup providers, and each provider's own counters.
  fallbacks?: string[];
  by_provider?: Record<string, ProviderUsage>;
}

export interface ProviderUsage {
  model: string;
  api_calls: number;
  cache_hits: number;
  disabled: string | null;
}

export type Weights = Record<string, number>;

/** A research analyst's scorecard (GET /api/research?analyst=free|claude). */
export interface ResearchStats {
  n: number;
  hit_rate: number | null;
  avg_result: number | null;
}

export interface ResearchPrediction {
  id: string;
  made: number;
  expires: number;
  asset: string;
  direction: "long" | "short";
  conviction: number;
  horizon_days: number;
  catalyst: string;
  invalidation: string;
  price: number | null;
  status: "open" | "scored" | "awaiting price" | "no price";
  result?: number;
  result_so_far?: number | null;
  exit_price?: number;
  hit?: boolean;
}

export interface ResearchRun {
  time: number;
  provider: string | null;
  model: string | null;
  regime: "risk_on" | "neutral" | "risk_off" | null;
  market_view: string | null;
  watchlist: string[] | null;
  fear_greed: number | null;
  sources: Record<string, number> | null;
  source_errors: Record<string, string> | null;
  error: string | null;
  issues: string[] | null;
  n_predictions: number;
  briefing?: string | null;
}

export interface ResearchScorecard {
  updated: number;
  runs: number;
  predictions: number;
  overall: ResearchStats;
  by_conviction: Record<string, ResearchStats>;
  by_direction: Record<string, ResearchStats>;
  rows: ResearchPrediction[];
  recent_runs: ResearchRun[];
}

/** Polymarket paper bets and backtest (GET /api/polymarket). */
export interface PmBlock {
  markets: number;
  contested: number;
  brier_model: number | null;
  brier_market: number | null;
  bets: number;
  wins: number;
  staked: number;
  pnl: number;
  roi: number | null;
}

export interface PmBet {
  id: string;
  time: number;
  question: string;
  kind: string;
  resolves: number;
  side: "yes" | "no";
  price: number;
  stake: number;
  fee: number;
  expected_return: number;
  p_model: number;
  p_market: number;
  why?: string;
  settled?: { won: boolean; pnl: number; outcome: number; time: number };
}

export interface PmScanRow {
  question: string;
  kind: string;
  resolves: number;
  p_model: number;
  p_market: number;
  best_bid: number | null;
  best_ask: number | null;
  bet: { side: "yes" | "no"; price: number; expected_return: number } | null;
}

export interface PolymarketScorecard {
  updated: number;
  paper: {
    bets: number; open: number; settled: number; wins: number; staked: number; pnl: number; roi: number | null;
    brier_model: number | null; brier_market: number | null;
  };
  bets: PmBet[];
  scan: PmScanRow[];
  backtest?: {
    start: string;
    end: string;
    markets: number;
    params: Record<string, number>;
    by_vol_mult: Record<string, { overall: PmBlock; by_kind: Record<string, PmBlock>; by_month: Record<string, PmBlock> }>;
  };
}

/** Your own paper trades (GET/POST /api/mytrades). */
export interface MyTrade {
  id: string;
  time: number;
  symbol: string;
  asset_class: "stock" | "crypto";
  side: "long" | "short";
  amount: number;
  quantity: number;
  price: number;
  source: string;
  fee: number;
  stop: number | null;
  target: number | null;
  note: string;
  status: "open" | "closed";
  mark?: number | null;
  mark_error?: string;
  exit_price?: number;
  closed?: number;
  close_note?: string;
  pnl: number | null;
  result: number | null;
  hit?: "stop" | "target" | null;
}

export interface MyTradesBook {
  updated: number;
  trades: MyTrade[];
  summary: { open: number; closed: number; open_pnl: number; realized_pnl: number; wins: number; exposure: number };
  fee_bps: Record<string, number>;
}

async function postJson<T>(path: string, body: unknown): Promise<T> {
  let response: Response;
  try {
    response = await fetch(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  } catch {
    throw new ApiError("The sandbox API is not reachable.", null, true);
  }
  const data: unknown = await response.json().catch(() => ({}));
  if (!response.ok) {
    const message = typeof data === "object" && data !== null && "error" in data ? String(data.error) : response.statusText;
    throw new ApiError(message, response.status, false);
  }
  return data as T;
}

/** A plain-English overview of one agent spec (GET /api/explain). */
export interface StrategyOverview {
  spec: string;
  key: string;
  kind: "strategy" | "swarm" | "llm";
  title: string;
  rule: string;
  idea: string;
  works: string;
  struggles: string;
  settings: { name: string; value: string; help: string }[];
}

export interface SpecialistReport {
  name: string;
  description: string;
  weights: Weights;
  days_live: number | null;
  return_7d: number | null;
  return_30d: number | null;
  return_90d: number | null;
  volatility_30d: number | null;
  sharpe_30d: number | null;
  drawdown: number | null;
  max_drawdown: number | null;
  turnover_30d: number | null;
}

export interface SwarmDecision {
  time: number;
  requested: Weights;
  allocation: Weights;
  rationale: string;
  source: string;
  served_by: string | null;
  reports: SpecialistReport[];
}

export interface LlmDecision {
  time: number;
  weights: Weights;
  rationale: string;
  source: string;
  served_by: string | null;
  after_risk_limits?: Weights;
}

export type Allocator = { label: string; [key: string]: unknown } & Partial<LlmUsage> & {
  decisions?: SwarmDecision[];
};

export interface Allocation {
  time: number;
  allocation: Weights;
}

/** One decision that placed orders, with the agent's reason (every agent; the engine logs it). */
export interface DecisionLogEntry {
  time: number;
  orders: string[];
  reason: string | null;
}

export interface AgentExtra extends Partial<LlmUsage> {
  decision_log?: DecisionLogEntry[];
  /** Net perpetual-futures funding paid (negative = received); runs with funding data only. */
  funding_paid?: number;
  policy?: Policy;
  overlays?: Overlay[];
  // swarm
  allocator?: Allocator;
  allocate_every_days?: number;
  max_specialist?: number | null;
  allocations?: Allocation[];
  reports?: SpecialistReport[];
  // llm agent
  decide_every?: number;
  anonymized?: boolean;
  decisions?: LlmDecision[];
}

export interface AgentSummary {
  index: number;
  /** As recorded in the results file, e.g. "DualMomentum(top_k=3)". */
  name: string;
  /** The same in plain English, for display. */
  label: string;
  kind: AgentKind;
  metrics: Metrics;
  equity_curve: Curve;
  n_fills: number;
  n_rejections: number;
  n_errors: number;
  extra: AgentExtra;
}

export interface RunSummary extends RunHeader {
  benchmark: Metrics | null;
  benchmark_curve: Curve | null;
  agents: AgentSummary[];
  /** Present when the run was split into in-sample and out-of-sample periods (--split). */
  segments?: Segments | null;
}

export interface Segment {
  start_time: number;
  end_time: number;
  benchmark: Metrics;
  agents: Record<string, Metrics | null>;
}

export interface Segments {
  split_time: number;
  in_sample: Segment | null;
  out_of_sample: Segment | null;
}

export type FillKind =
  | "spot_buy"
  | "spot_sell"
  | "open_long"
  | "open_short"
  | "close_long"
  | "close_short"
  | "liquidation";

export interface Fill {
  time: number;
  kind: FillKind;
  symbol: string;
  quantity: number;
  price: number;
  fee: number;
  realized_pnl: number;
  position_id: number | string | null;
}

export interface Rejection {
  time: number;
  reason: string;
  order: { type?: string; [key: string]: unknown };
}

export interface AgentDetail {
  index: number;
  /** As recorded in the results file, e.g. "DualMomentum(top_k=3)". */
  name: string;
  /** The same in plain English, for display. */
  label: string;
  kind: AgentKind;
  metrics: Metrics;
  equity_curve: Curve;
  fills: Fill[];
  fills_total: number;
  offset: number;
  limit: number;
  rejections: Rejection[];
  rejections_total: number;
  errors: string[];
  extra: AgentExtra;
  /** Plain names of a swarm's specialists, by recorded name. */
  specialist_labels: Record<string, string>;
}

/** A failed request. `unreachable` means the API itself is not answering (not started, or a proxy error). */
export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number | null,
    readonly unreachable: boolean,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

async function getJson<T>(path: string, signal?: AbortSignal): Promise<T> {
  let response: Response;
  try {
    response = await fetch(path, { signal, headers: { Accept: "application/json" } });
  } catch (e) {
    if (e instanceof DOMException && e.name === "AbortError") throw e;
    throw new ApiError("The sandbox API is not reachable.", null, true);
  }
  const isJson = (response.headers.get("Content-Type") ?? "").includes("application/json");
  if (!isJson) {
    // The dev proxy answers with a non-JSON 5xx when the Python server is down.
    throw new ApiError("The sandbox API is not reachable.", response.status, true);
  }
  const body: unknown = await response.json();
  if (!response.ok) {
    const message =
      typeof body === "object" && body !== null && "error" in body ? String(body.error) : response.statusText;
    throw new ApiError(message, response.status, false);
  }
  return body as T;
}

const enc = encodeURIComponent;

// Run summaries are a few MB and backtests do not change while a page is open, so they are
// shared between the run view and its agent views. A failed request is not kept.
// Live runs change every bar: `{ fresh: true }` refetches and replaces the cached entry only
// once the new copy has arrived, so other views never see a gap.
const summaries = new Map<string, Promise<RunSummary>>();
const overviews = new Map<string, Promise<StrategyOverview>>();

export const api = {
  runs: (signal?: AbortSignal) => getJson<RunHeader[]>("/api/runs", signal),

  run(id: string, { fresh = false }: { fresh?: boolean } = {}): Promise<RunSummary> {
    if (fresh) {
      const next = getJson<RunSummary>(`/api/runs/${enc(id)}`).then(maskShortRun);
      next.then(() => summaries.set(id, next), () => {});
      return next;
    }
    let pending = summaries.get(id);
    if (!pending) {
      pending = getJson<RunSummary>(`/api/runs/${enc(id)}`).then(maskShortRun);
      pending.catch(() => summaries.delete(id));
      summaries.set(id, pending);
    }
    return pending;
  },

  research: (analyst: Analyst, signal?: AbortSignal) =>
    getJson<ResearchScorecard>(`/api/research?analyst=${analyst}`, signal),
  polymarket: (signal?: AbortSignal) => getJson<PolymarketScorecard>("/api/polymarket", signal),
  myTrades: (signal?: AbortSignal) => getJson<MyTradesBook>("/api/mytrades", signal),
  openTrade: (t: { symbol: string; side: string; amount: number; note: string; stop?: number; target?: number }) =>
    postJson<MyTrade>("/api/mytrades", { action: "open", ...t }),
  closeTrade: (id: string, note: string) => postJson<MyTrade>("/api/mytrades", { action: "close", id, note }),

  explain(spec: string): Promise<StrategyOverview> {
    let pending = overviews.get(spec);
    if (!pending) {
      pending = getJson<StrategyOverview>(`/api/explain?spec=${enc(spec)}`);
      pending.catch(() => overviews.delete(spec));
      overviews.set(spec, pending);
    }
    return pending;
  },

  agent: (id: string, index: number, offset: number, limit: number, signal?: AbortSignal) =>
    getJson<AgentDetail>(`/api/runs/${enc(id)}/agents/${index}?offset=${offset}&limit=${limit}`, signal).then(maskShortAgent),
};
