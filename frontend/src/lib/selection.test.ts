import { describe, expect, it } from "vitest";
import { MAX_SERIES, select, toggle } from "./selection";

describe("series selection", () => {
  it("assigns slots in order", () => {
    expect([...select(new Map(), [4, 2, 9])]).toEqual([[4, 0], [2, 1], [9, 2]]);
  });
  it("keeps survivors' slots and reuses the freed ones", () => {
    const start = select(new Map(), [4, 2, 9]);
    const removed = toggle(start, 2);
    expect([...removed]).toEqual([[4, 0], [9, 2]]);
    const added = toggle(removed, 7);
    expect(added.get(7)).toBe(1);
    expect(added.get(9)).toBe(2);
  });
  it("caps at the palette size", () => {
    const full = select(new Map(), Array.from({ length: 12 }, (_, i) => i));
    expect(full.size).toBe(MAX_SERIES);
    expect([...toggle(full, 20)]).toEqual([...full]);
    expect(toggle(full, 3).size).toBe(MAX_SERIES - 1);
  });
  it("ignores duplicates", () => {
    expect(select(new Map(), [1, 1, 2]).size).toBe(2);
  });
});
