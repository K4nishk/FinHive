import { describe, expect, it } from "vitest";
import { addToDate, isIsoDate } from "./dates";

describe("dates", () => {
  it("adds months and clamps to the month's last day", () => {
    expect(addToDate("2026-01-31", 1, "months")).toBe("2026-02-28");
    expect(addToDate("2024-01-31", 1, "months")).toBe("2024-02-29");
    expect(addToDate("2026-11-15", 3, "months")).toBe("2027-02-15");
  });
  it("adds days across a month end", () => {
    expect(addToDate("2026-12-30", 3, "days")).toBe("2027-01-02");
  });
  it("accepts only real days between 1900 and 2200", () => {
    expect(isIsoDate("2026-02-28")).toBe(true);
    expect(isIsoDate("2026-02-30")).toBe(false);
    expect(isIsoDate("1899-12-31")).toBe(false);
    expect(isIsoDate("26-02-28")).toBe(false);
  });
});
