import { describe, expect, it } from "vitest";
import type { LiveInfo, Metrics } from "../api";
import { byAttention, hasTraded, leader, runVerdict } from "./runs";

const m = (total_return: number | null, n_trades: number | null): Metrics => ({
  total_return, n_trades, cagr: null, volatility: null, sharpe: null, sortino: null, max_drawdown: null,
  calmar: null, n_round_trips: null, win_rate: null, total_fees: null, final_equity: null, exposure: null,
});
const agent = (name: string, ret: number | null, trades: number | null) => ({ name, metrics: m(ret, trades) });

describe("hasTraded", () => {
  it("is true only for a positive trade count", () => {
    expect(hasTraded(m(0, 3))).toBe(true);
    expect(hasTraded(m(0, 0))).toBe(false);
    expect(hasTraded(m(0, null))).toBe(false);
  });
});

describe("leader", () => {
  it("skips agents that never traded, even when they hold more", () => {
    const agents = [agent("idle", 0, 0), agent("dm", -0.043, 17), agent("rsi", -0.178, 18)];
    expect(leader(agents)?.name).toBe("dm");
  });
  it("is undefined when nobody has traded", () => {
    expect(leader([agent("idle", 0, 0)])).toBeUndefined();
  });
});

describe("runVerdict", () => {
  it("says how far the leader is ahead of the benchmark", () => {
    const agents = [agent("idle", 0, 0), agent("DualMomentum", -0.043, 17)];
    expect(runVerdict(agents, m(-0.324, 0))).toBe("DualMomentum leads at −4.3%, 28.1 pts ahead of the benchmark.");
  });
  it("uses the agent's plain name when it has one", () => {
    const a = { ...agent("NewsTrader", 0.05, 2), label: "AI news trader · long only" };
    expect(runVerdict([a], null)).toBe("AI news trader · long only leads at +5.0%.");
  });
  it("says behind when the benchmark is higher", () => {
    expect(runVerdict([agent("A", 0.05, 2)], m(0.1, 0))).toBe("A leads at +5.0%, 5.0 pts behind the benchmark.");
  });
  it("says level when they round to the same return", () => {
    expect(runVerdict([agent("A", 0.1, 2)], m(0.1001, 0))).toBe("A leads at +10.0%, level with the benchmark.");
  });
  it("leaves the benchmark out when there is none", () => {
    expect(runVerdict([agent("A", 0.05, 2)], null)).toBe("A leads at +5.0%.");
  });
  it("covers runs where nobody has traded, or there are no agents", () => {
    expect(runVerdict([agent("A", 0, 0)], m(0.1, 0))).toBe("No agent has traded yet.");
    expect(runVerdict([], null)).toBe("No agents in this run yet.");
  });
});

describe("byAttention", () => {
  const NOW = Date.UTC(2026, 11, 15, 12);
  const live = (status: string, updated_at: number): LiveInfo => ({
    name: "x", status, started_at: 0, interval: "1h", last_bar_time: null, next_bar_due: null, updated_at,
    bars_processed: 0, latest_prices: null, message: null, issues: null,
  });
  it("puts errors, then stale sessions, first and keeps the rest in order", () => {
    const runs = [
      { id: "ok1", live: live("running", NOW) },
      { id: "stale", live: live("running", NOW - 10 * 3_600_000) },
      { id: "ok2", live: live("waiting", NOW) },
      { id: "err", live: live("error", NOW) },
    ];
    expect(byAttention(runs, NOW).map((r) => r.id)).toEqual(["err", "stale", "ok1", "ok2"]);
  });
});
