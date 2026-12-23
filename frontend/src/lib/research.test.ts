import { describe, expect, it } from "vitest";
import { analystFrom } from "./research";

describe("analystFrom", () => {
  it("reads the analyst from the page address", () => {
    expect(analystFrom("claude")).toBe("claude");
    expect(analystFrom("free")).toBe("free");
  });
  it("falls back to the free model, which the live news traders use", () => {
    expect(analystFrom(null)).toBe("free");
    expect(analystFrom("gpt")).toBe("free");
  });
});
