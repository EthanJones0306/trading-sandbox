import { describe, expect, it } from "vitest";
import { pollDelay } from "./polling";

describe("pollDelay", () => {
  it("waits out the rest of the interval", () => {
    expect(pollDelay(1000, 1000, 60_000)).toBe(60_000);
    expect(pollDelay(0, 45_000, 60_000)).toBe(15_000);
  });
  it("polls at once when a poll is overdue (e.g. the tab was hidden)", () => {
    expect(pollDelay(0, 5 * 60_000, 60_000)).toBe(0);
  });
  it("starts over if the clock went backwards", () => {
    expect(pollDelay(10_000, 5_000, 60_000)).toBe(60_000);
  });
});
