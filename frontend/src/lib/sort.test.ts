import { describe, expect, it } from "vitest";
import { sortBy } from "./sort";

const rows = [
  { name: "a", v: 2 },
  { name: "b", v: null },
  { name: "c", v: -1 },
  { name: "d", v: 2 },
  { name: "e", v: Number.NaN },
  { name: "f", v: 5 },
];

describe("sortBy", () => {
  it("sorts descending with missing values last and ties stable", () => {
    expect(sortBy(rows, (r) => r.v, "desc").map((r) => r.name)).toEqual(["f", "a", "d", "c", "b", "e"]);
  });
  it("sorts ascending with missing values still last", () => {
    expect(sortBy(rows, (r) => r.v, "asc").map((r) => r.name)).toEqual(["c", "a", "d", "f", "b", "e"]);
  });
  it("does not mutate its input", () => {
    const copy = [...rows];
    sortBy(rows, (r) => r.v, "asc");
    expect(rows).toEqual(copy);
  });
});
