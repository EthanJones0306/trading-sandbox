import { describe, expect, it } from "vitest";
import { orderTone, parseReason, reasonSummary } from "./reason";

describe("parseReason", () => {
  it("splits a swarm reason into a headline and labelled sections", () => {
    const r = parseReason(
      "New allocation. AI allocator (openai/gpt-oss-120b): Everything is falling, so cash. " +
        "Shares: DualMomentum 50%, SMATrend 50%. DualMomentum: 30-day returns: BTC -9.6%, ETH -17.1%. " +
        "Holding the top 2 that rose: none rose, so cash. SMATrend: 20-day vs 50-day average: BTC down (1 vs 2); " +
        "ETH down (3 vs 4). Targets: all cash.",
    );
    expect(r.headline).toBe("New allocation.");
    expect(r.sections.map((s) => s.label)).toEqual([
      "AI allocator (openai/gpt-oss-120b)", "Shares", "DualMomentum", "SMATrend", "Targets",
    ]);
    // a long sentence with a colon stays inside its section
    expect(r.sections[2]?.items).toEqual([
      "30-day returns: BTC -9.6%, ETH -17.1%. Holding the top 2 that rose: none rose, so cash",
    ]);
    expect(r.sections[3]?.items).toEqual(["20-day vs 50-day average: BTC down (1 vs 2)", "ETH down (3 vs 4)"]);
  });

  it("lists each analyst call on its own line", () => {
    const r = parseReason(
      "Analyst calls in force: short BTC 7/10: ETF outflows.; short ETH 7/10: funding high. " +
        "Dropped: long SOL: the price moved -8.4% since the call. Targets: short BTC 21%.",
    );
    expect(r.headline).toBeNull();
    expect(r.sections[0]).toEqual({ label: "Analyst calls in force", items: ["short BTC 7/10: ETF outflows", "short ETH 7/10: funding high"] });
    expect(r.sections.map((s) => s.label)).toEqual(["Analyst calls in force", "Dropped", "Targets"]);
  });

  it("keeps a plain sentence as the headline and honours line breaks", () => {
    expect(parseReason("First decision: splitting the cash equally.")).toEqual({
      headline: null, sections: [{ label: "First decision", items: ["splitting the cash equally"] }],
    });
    expect(parseReason("Holding everything.\nTargets: SPY 50%")).toEqual({
      headline: "Holding everything.", sections: [{ label: "Targets", items: ["SPY 50%"] }],
    });
    expect(parseReason(null)).toEqual({ headline: null, sections: [] });
  });
});

describe("reasonSummary and orderTone", () => {
  it("summarises in one line", () => {
    expect(reasonSummary("New allocation. Shares: A 50%")).toBe("New allocation.");
    expect(reasonSummary("Targets: SPY 12%; QQQ 12%")).toBe("Targets: SPY 12%; QQQ 12%");
    expect(reasonSummary("x".repeat(200), 10)).toHaveLength(10);
  });
  it("colours orders by direction, old and new wording", () => {
    expect(orderTone("Buy $1,005 of BTC")).toBe("buy");
    expect(orderTone("buy 0.01 BTCUSDT")).toBe("buy");
    expect(orderTone("Open short ETH: $622 at 5x")).toBe("sell");
    expect(orderTone("Trim long ADA ($300)")).toBe("neutral");
  });
});
