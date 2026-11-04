import { describe, expect, it } from "vitest";
import type { Metrics } from "../api";
import { maskShortAgent, maskShortRun, MIN_ANNUALISE_DAYS, tooShortToAnnualise, withoutAnnualised } from "./metrics";

const DAY = 86_400_000;
const metrics: Metrics = {
  total_return: 0.01, cagr: 5.5e8, volatility: 0.2, sharpe: 267, sortino: 300, max_drawdown: 0, calmar: 9,
  n_trades: 3, n_round_trips: 0, win_rate: null, total_fees: 1, final_equity: 10_100, exposure: 1,
};

describe("annualised figures on short runs", () => {
  it("knows when a run is too short", () => {
    expect(tooShortToAnnualise(0, 4 * 3_600_000)).toBe(true);
    expect(tooShortToAnnualise(0, MIN_ANNUALISE_DAYS * DAY)).toBe(false);
    expect(tooShortToAnnualise(null, 5)).toBe(true);
  });

  it("blanks only the yearly figures", () => {
    const m = withoutAnnualised(metrics);
    expect([m.cagr, m.sharpe, m.sortino, m.calmar]).toEqual([null, null, null, null]);
    expect([m.total_return, m.volatility, m.max_drawdown, m.final_equity]).toEqual([0.01, 0.2, 0, 10_100]);
  });

  it("masks short runs and leaves long ones alone", () => {
    const run = { start_time: 0, end_time: 4 * 3_600_000, benchmark: metrics, agents: [{ metrics }] };
    const masked = maskShortRun(run);
    expect(masked.benchmark?.sharpe).toBeNull();
    expect(masked.agents[0]?.metrics.cagr).toBeNull();
    const long = { ...run, end_time: 60 * DAY };
    expect(maskShortRun(long)).toBe(long);
    expect(maskShortRun({ ...run, benchmark: null }).benchmark).toBeNull();
  });

  it("masks a short agent detail by its curve", () => {
    const short = maskShortAgent({ metrics, equity_curve: [[0, 1], [3_600_000, 1]] as [number, number][] });
    expect(short.metrics.sharpe).toBeNull();
    const long = { metrics, equity_curve: [[0, 1], [40 * DAY, 1]] as [number, number][] };
    expect(maskShortAgent(long)).toBe(long);
  });
});
