import { describe, expect, it } from "vitest";
import {
  axisDateFormat, fmtPts,
  fmtCompact, fmtDate, fmtDateTime, fmtDays, fmtDecimal, fmtDrawdown, fmtIso, fmtMoney, fmtNum,
  fmtPct, fmtSignedMoney, fmtSymbols, MISSING, parseIssue, tone,
} from "./format";

describe("percentages", () => {
  it("signs by default, uses a real minus and one decimal", () => {
    expect(fmtPct(0.47213)).toBe("+47.2%");
    expect(fmtPct(-0.3374)).toBe("−33.7%");
    expect(fmtPct(12.5)).toBe("+1,250.0%");
  });
  it("can drop the sign and change precision", () => {
    expect(fmtPct(0.4043, { sign: false })).toBe("40.4%");
    expect(fmtPct(0.12345, { digits: 2 })).toBe("+12.35%");
  });
  it("never shows a signed zero", () => {
    expect(fmtPct(0)).toBe("0.0%");
    expect(fmtPct(-0.00001)).toBe("0.0%");
  });
  it("renders drawdowns as losses", () => {
    expect(fmtDrawdown(0.25)).toBe("−25.0%");
    expect(fmtDrawdown(0)).toBe("0.0%");
  });
  it("marks missing values", () => {
    expect(fmtPct(null)).toBe(MISSING);
    expect(fmtPct(undefined)).toBe(MISSING);
    expect(fmtPct(Number.NaN)).toBe(MISSING);
    expect(fmtDrawdown(null)).toBe(MISSING);
  });
});

describe("money and numbers", () => {
  it("formats money with $ and two decimals", () => {
    expect(fmtMoney(13499.934)).toBe("$13,499.93");
    expect(fmtMoney(-1644.5)).toBe("−$1,644.50");
    expect(fmtMoney(-0.001)).toBe("$0.00");
    expect(fmtMoney(null)).toBe(MISSING);
  });
  it("signs profit and loss", () => {
    expect(fmtSignedMoney(32.94)).toBe("+$32.94");
    expect(fmtSignedMoney(-5)).toBe("−$5.00");
    expect(fmtSignedMoney(0)).toBe("$0.00");
  });
  it("formats ratios, decimals and compact counts", () => {
    expect(fmtNum(2.4231)).toBe("2.42");
    expect(fmtNum(-0.118)).toBe("−0.12");
    expect(fmtDecimal(0.0105283576)).toBe("0.010528");
    expect(fmtDecimal(94078.785885, 2)).toBe("94,078.79");
    expect(fmtCompact(1284)).toBe("1,284");
    expect(fmtCompact(57000)).toBe("57K");
    expect(fmtCompact(12_900)).toBe("12.9K");
    expect(fmtCompact(4_200_000)).toBe("4.2M");
  });
});

describe("dates (UTC)", () => {
  const t = Date.UTC(2026, 2, 12, 14, 5); // 12 Mar 2026 14:05 UTC
  it("formats dates and times in UTC", () => {
    expect(fmtDate(t)).toBe("12 Mar 2026");
    expect(fmtDateTime(t)).toBe("12 Mar 2026, 14:05");
    expect(fmtDate(Date.UTC(2025, 8, 1))).toBe("1 Sep 2025");
    expect(fmtIso("2026-11-01T07:33:09Z")).toBe("1 Nov 2026, 07:33");
    expect(fmtDate(null)).toBe(MISSING);
  });
  it("counts days", () => {
    expect(fmtDays(Date.UTC(2025, 0, 1), Date.UTC(2025, 0, 31))).toBe("30 days");
  });
});

describe("issues and tone", () => {
  it("splits a leading bar time off issue strings", () => {
    expect(parseIssue("1707436800000: weights summed to 1.07")).toEqual({ time: 1707436800000, text: "weights summed to 1.07" });
    expect(parseIssue("could not write reply to cache")).toEqual({ time: null, text: "could not write reply to cache" });
  });
  it("classifies signs", () => {
    expect(tone(0.1)).toBe("up");
    expect(tone(-0.1)).toBe("down");
    expect(tone(0)).toBe("flat");
    expect(tone(null)).toBe("flat");
  });
});

describe("axisDateFormat", () => {
  it("shows days for short spans and months for long ones", () => {
    const t = Date.UTC(2026, 2, 12);
    expect(axisDateFormat(t, t + 30 * 86_400_000)(t)).toBe("12 Mar");
    expect(axisDateFormat(t, t + 400 * 86_400_000)(t)).toBe("Mar 2026");
  });
});

describe("fmtPts", () => {
  it("formats percentage-point differences", () => {
    expect(fmtPts(0.64)).toBe("+64.0 pts");
    expect(fmtPts(-0.004)).toBe("−0.4 pts");
    expect(fmtPts(0)).toBe("0.0 pts");
  });
});

describe("fmtSymbols", () => {
  it("lists short universes in full and shortens wide ones", () => {
    expect(fmtSymbols(["A", "B"])).toBe("A, B");
    expect(fmtSymbols(["A", "B", "C", "D"], 2)).toBe("A, B … +2 more");
    expect(fmtSymbols(null)).toBe("—");
  });
});

describe("decisionFor", () => {
  it("finds the latest decision before a fill", async () => {
    const { decisionFor } = await import("../components/agent/DecisionLog");
    const log = [{ time: 10, orders: [], reason: "a" }, { time: 20, orders: [], reason: "b" }];
    expect(decisionFor(log, 15)?.reason).toBe("a");
    expect(decisionFor(log, 21)?.reason).toBe("b");
    expect(decisionFor(log, 20)?.reason).toBe("a"); // a fill comes after its decision
    expect(decisionFor(log, 5)).toBeUndefined();
  });
});
