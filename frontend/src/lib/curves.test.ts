import { describe, expect, it } from "vitest";
import type { Allocation, Curve } from "../api";
import { CASH, foldShares, makeGrid, orderedKeys, OTHER, withCash, resample, stepRows, timeExtent, toDrawdowns, toReturns, toRows } from "./curves";

describe("toReturns", () => {
  it("normalises equity to % return from the first point", () => {
    expect(toReturns([[0, 10000], [1, 12500], [2, 7500]])).toEqual([[0, 0], [1, 0.25], [2, -0.25]]);
  });
  it("returns nothing for empty or non-positive bases", () => {
    expect(toReturns([])).toEqual([]);
    expect(toReturns([[0, 0], [1, 5]])).toEqual([]);
  });
});

describe("toDrawdowns", () => {
  it("measures each point against the running peak", () => {
    const dd = toDrawdowns([[0, 100], [1, 120], [2, 90], [3, 130], [4, 117]]);
    expect(dd.map(([, v]) => Number(v.toFixed(4)))).toEqual([0, 0, -0.25, 0, -0.1]);
    expect(dd.map(([t]) => t)).toEqual([0, 1, 2, 3, 4]);
  });
  it("handles empty curves", () => {
    expect(toDrawdowns([])).toEqual([]);
  });
});

describe("grid resampling", () => {
  const curve: Curve = [[10, 1], [12, -5], [14, 3], [30, 4]];
  it("makes an even grid with both ends", () => {
    expect(makeGrid(0, 100, 5)).toEqual([0, 25, 50, 75, 100]);
    expect(makeGrid(5, 5, 10)).toEqual([5]);
  });
  it("holds the last value and is null before the curve starts", () => {
    expect(resample(curve, [0, 10, 15, 20, 30, 40], "last")).toEqual([null, 1, 3, 3, 4, 4]);
  });
  it("keeps troughs in min mode", () => {
    expect(resample(curve, [0, 15, 20, 30], "min")).toEqual([null, -5, 3, 4]);
  });
  it("builds chart rows keyed by series", () => {
    expect(toRows([0, 1], [{ key: "a", values: [1, 2] }, { key: "b", values: [null] }])).toEqual([
      { t: 0, a: 1, b: null },
      { t: 1, a: 2, b: null },
    ]);
  });
  it("finds the time extent of several curves", () => {
    expect(timeExtent([[[5, 1], [9, 1]], [], [[2, 1], [7, 1]]])).toEqual([2, 9]);
    expect(timeExtent([[]])).toBeNull();
  });
});

describe("allocation steps", () => {
  const allocations: Allocation[] = [
    { time: 100, allocation: { A: 0.5, B: 0.5 } },
    { time: 200, allocation: { B: 0.4, C: 0.6 } },
  ];
  it("orders keys by preference then first appearance, dropping all-zero ones", () => {
    const maps = allocations.map((a) => a.allocation);
    expect(orderedKeys(maps)).toEqual(["A", "B", "C"]);
    expect(orderedKeys(maps, ["C", "Z"])).toEqual(["C", "A", "B"]);
  });
  it("fills missing shares with 0 and extends the last step to the end", () => {
    expect(stepRows(allocations, ["A", "B", "C"], 300)).toEqual([
      { t: 100, A: 0.5, B: 0.5, C: 0 },
      { t: 200, A: 0, B: 0.4, C: 0.6 },
      { t: 300, A: 0, B: 0.4, C: 0.6 },
    ]);
    expect(stepRows([], ["A"], 300)).toEqual([]);
  });
});

describe("foldShares", () => {
  const allocations = [
    { time: 1, allocation: { A: 0.5, B: 0.3, C: 0.1, D: 0.1 } },
    { time: 2, allocation: { A: 0.3, B: 0.2, C: 0.0, D: 0.5 } },
  ];
  it("leaves small sets alone", () => {
    expect(foldShares(allocations, ["A", "B", "C", "D"], 4).keys).toEqual(["A", "B", "C", "D"]);
  });
  it("folds the smallest keys into Other, keeping the original order", () => {
    const folded = foldShares(allocations, ["A", "B", "C", "D"], 3);
    expect(folded.keys).toEqual(["A", "D", OTHER]);
    expect(folded.allocations[0]?.allocation).toEqual({ A: 0.5, D: 0.1, [OTHER]: 0.4 });
  });
});

describe("withCash", () => {
  it("adds the uninvested remainder", () => {
    const out = withCash([{ time: 1, allocation: { A: 0.25, B: 0.5 } }, { time: 2, allocation: {} }, { time: 3, allocation: { A: 1.2 } }]);
    expect(out.map((a) => a.allocation[CASH])).toEqual([0.25, 1, 0]);
    expect(out[0]?.allocation.A).toBe(0.25);
  });
});
