import { describe, expect, it } from "vitest";
import { formatWhen } from "./utils";

describe("formatWhen", () => {
  it("reads like 06 Dec 10:42, in 24 hours, and adds the year for paper", () => {
    const at = new Date(2026, 11, 6, 10, 42).toISOString(); // this computer's own 10:42, so the zone does not matter
    expect(formatWhen(at)).toBe("06 Dec 10:42");
    expect(formatWhen(at, { year: true })).toBe("06 Dec 2026 10:42");
    expect(formatWhen(new Date(2026, 11, 6, 22, 5).toISOString())).toBe("06 Dec 22:05");
  });

  it("is empty for nothing or for text that is not a date", () => {
    expect(formatWhen(null)).toBe("");
    expect(formatWhen(undefined)).toBe("");
    expect(formatWhen("not a date")).toBe("");
  });
});
