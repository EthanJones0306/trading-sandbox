import { describe, expect, it } from "vitest";
import { niceTicks, valueRange } from "./ticks";

describe("niceTicks", () => {
  it("covers drawdowns with round steps ending at 0", () => {
    expect(niceTicks(-0.38, 0)).toEqual([-0.4, -0.3, -0.2, -0.1, 0]);
  });
  it("covers returns on both sides of zero", () => {
    expect(niceTicks(-0.62, 0.68)).toEqual([-0.75, -0.5, -0.25, 0, 0.25, 0.5, 0.75]);
  });
  it("always includes zero and handles flat data", () => {
    expect(niceTicks(0.1, 0.4)).toEqual([0, 0.1, 0.2, 0.3, 0.4]);
    expect(niceTicks(0, 0)).toEqual([0]);
  });
});

describe("valueRange", () => {
  it("spans the chosen keys, skipping nulls", () => {
    expect(valueRange([{ t: 0, a: 1, b: null }, { t: 1, a: -2, b: 5 }], ["a", "b"])).toEqual([-2, 5]);
    expect(valueRange([{ t: 0, a: null }], ["a"])).toEqual([0, 0]);
  });
});
