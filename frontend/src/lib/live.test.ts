import { describe, expect, it } from "vitest";
import type { LiveInfo, RunHeader, RunInfo } from "../api";
import {
  fmtCountdown,
  fmtRelative,
  fmtSpan,
  intervalMs,
  isLiveRun,
  isStale,
  liveFirst,
  liveState,
  staleAfterMs,
} from "./live";

const MIN = 60_000;
const HOUR = 60 * MIN;
const DAY = 24 * HOUR;
const NOW = Date.UTC(2026, 10, 4, 12, 0);

const live = (over: Partial<LiveInfo> = {}): LiveInfo => ({
  name: "main",
  status: "running",
  started_at: NOW - 5 * HOUR,
  interval: "1h",
  last_bar_time: NOW - 2 * HOUR,
  next_bar_due: NOW + 10 * MIN,
  updated_at: NOW - 10 * MIN,
  bars_processed: 4,
  latest_prices: { BTCUSDT: 100_000 },
  message: "",
  issues: [],
  ...over,
});

const info = (command: string) => ({ command, interval: "1h" }) as RunInfo;
type Detectable = Pick<RunHeader, "id" | "run" | "live">;

describe("intervalMs", () => {
  it("parses candle intervals", () => {
    expect(intervalMs("1h")).toBe(HOUR);
    expect(intervalMs("15m")).toBe(15 * MIN);
    expect(intervalMs("4h")).toBe(4 * HOUR);
    expect(intervalMs("1d")).toBe(24 * HOUR);
    expect(intervalMs("1w")).toBe(7 * 24 * HOUR);
  });
  it("rejects anything else", () => {
    expect(intervalMs("")).toBeNull();
    expect(intervalMs(null)).toBeNull();
    expect(intervalMs("hourly")).toBeNull();
    expect(intervalMs("0h")).toBeNull();
  });
});

describe("isLiveRun", () => {
  it("detects the live block or the live command", () => {
    expect(isLiveRun({ id: "x", run: null, live: live() })).toBe(true);
    expect(isLiveRun({ id: "x", run: info("live") })).toBe(true);
  });
  it("leaves backtests alone, even named live-*", () => {
    expect(isLiveRun({ id: "live-ish", run: info("run"), live: null })).toBe(false);
    expect(isLiveRun({ id: "h1-2025", run: null })).toBe(false);
  });
  it("falls back to the id prefix when the file has no run info", () => {
    expect(isLiveRun({ id: "live-main", run: null })).toBe(true);
  });
});

describe("staleness", () => {
  it("allows two bars plus five minutes", () => {
    expect(staleAfterMs("1h")).toBe(2 * HOUR + 5 * MIN);
    expect(staleAfterMs("15m")).toBe(35 * MIN);
    expect(staleAfterMs("nonsense")).toBe(2 * HOUR + 5 * MIN); // assumes hourly
  });
  it("is stale only past the limit", () => {
    const overdue = { next_bar_due: NOW - 2 * HOUR };
    expect(isStale(live({ ...overdue, updated_at: NOW - (2 * HOUR + 5 * MIN) }), NOW)).toBe(false);
    expect(isStale(live({ ...overdue, updated_at: NOW - (2 * HOUR + 5 * MIN) - 1 }), NOW)).toBe(true);
    expect(isStale(live({ updated_at: null }), NOW)).toBe(false);
  });
  it("is not stale while the next bar isn't due yet (a stock session over a weekend)", () => {
    const quiet = { interval: "1d", updated_at: NOW - 3 * DAY };
    expect(isStale(live({ ...quiet, next_bar_due: NOW + 8 * HOUR }), NOW)).toBe(false);
    expect(isStale(live({ ...quiet, next_bar_due: NOW - DAY }), NOW)).toBe(false); // within a bar of due
    expect(isStale(live({ ...quiet, next_bar_due: NOW - DAY - 6 * MIN }), NOW)).toBe(true);
    expect(isStale(live({ ...quiet, next_bar_due: null }), NOW)).toBe(true);
  });
});

describe("liveState", () => {
  it("reports the runner's status while it is fresh", () => {
    expect(liveState(live(), NOW)).toBe("running");
    expect(liveState(live({ status: "waiting" }), NOW)).toBe("waiting");
    expect(liveState(live({ status: "error" }), NOW)).toBe("error");
  });
  it("marks old running and waiting sessions stale, but keeps errors", () => {
    const old = NOW - 6 * HOUR;
    expect(liveState(live({ updated_at: old, next_bar_due: old + HOUR }), NOW)).toBe("stale");
    expect(liveState(live({ status: "waiting", updated_at: old, next_bar_due: old + HOUR }), NOW)).toBe("stale");
    expect(liveState(live({ status: "error", updated_at: old, next_bar_due: old + HOUR }), NOW)).toBe("error");
  });
  it("handles missing or unexpected blocks", () => {
    expect(liveState(null, NOW)).toBe("unknown");
    expect(liveState(live({ status: "paused" }), NOW)).toBe("unknown");
  });
});

describe("liveFirst", () => {
  it("puts live runs first and keeps the order within groups", () => {
    const runs: Detectable[] = [
      { id: "a", run: info("run") },
      { id: "live-b", run: info("live"), live: live() },
      { id: "c", run: info("run") },
      { id: "live-d", run: info("live") },
    ];
    expect(liveFirst(runs).map((r) => r.id)).toEqual(["live-b", "live-d", "a", "c"]);
    expect(runs.map((r) => r.id)).toEqual(["a", "live-b", "c", "live-d"]);
  });
});

describe("relative times", () => {
  it("formats spans in one or two units", () => {
    expect(fmtSpan(45_000)).toBe("45 s");
    expect(fmtSpan(12 * MIN + 30_000)).toBe("12 min");
    expect(fmtSpan(3 * HOUR)).toBe("3 h");
    expect(fmtSpan(3 * HOUR + 5 * MIN)).toBe("3 h 5 min");
    expect(fmtSpan(50 * HOUR)).toBe("2 d 2 h");
    expect(fmtSpan(-90_000)).toBe("1 min");
  });
  it("says in / ago / just now", () => {
    expect(fmtRelative(NOW + 12 * MIN, NOW)).toBe("in 12 min");
    expect(fmtRelative(NOW - 3 * HOUR, NOW)).toBe("3 h ago");
    expect(fmtRelative(NOW + 2000, NOW)).toBe("just now");
    expect(fmtRelative(null, NOW)).toBe("—");
  });
  it("counts down to the next bar and notices when it is overdue", () => {
    expect(fmtCountdown(NOW + 10 * MIN, NOW)).toBe("in 10 min");
    expect(fmtCountdown(NOW + 30_000, NOW)).toBe("in 30 s");
    expect(fmtCountdown(NOW - 30_000, NOW)).toBe("due now");
    expect(fmtCountdown(NOW - 7 * MIN, NOW)).toBe("overdue by 7 min");
    expect(fmtCountdown(undefined, NOW)).toBe("—");
  });
});
