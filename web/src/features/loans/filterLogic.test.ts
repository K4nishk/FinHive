import { describe, expect, it } from "vitest";
import { distinctKeys, monthsByYear, passesExactFilter } from "./filterLogic";

describe("exact filter", () => {
  it("bg1 never matches bg13 (filter_architecture.md checkpoint)", () => {
    expect(passesExactFilter(["bg1"], "bg13", "exact")).toBe(false);
    expect(passesExactFilter(["bg1"], "bg1", "exact")).toBe(true);
  });

  it("no model lets every row through, an empty selection lets none through", () => {
    expect(passesExactFilter(null, "anything", "exact")).toBe(true);
    expect(passesExactFilter([], "anything", "exact")).toBe(false);
  });

  it("a blank cell is selectable as its own value", () => {
    expect(passesExactFilter([""], null, "exact")).toBe(true);
    expect(passesExactFilter(["dg1"], null, "exact")).toBe(false);
  });
});

describe("month filter", () => {
  it("matches on YYYY-MM, not on the whole date", () => {
    expect(passesExactFilter(["2026-04"], "2026-04-17", "month")).toBe(true);
    expect(passesExactFilter(["2026-04"], "2025-04-17", "month")).toBe(false);
  });

  it("groups months under their year, blanks last", () => {
    const keys = distinctKeys(["2026-04-02", "2025-12-30", "2026-01-09", null, "2026-04-20"], "month");
    expect(keys).toEqual(["2025-12", "2026-01", "2026-04", ""]);
    expect([...monthsByYear(keys).entries()]).toEqual([
      ["2025", ["2025-12"]],
      ["2026", ["2026-01", "2026-04"]],
      ["", [""]],
    ]);
  });

  it("sorts group names the way people read them: bg2 before bg10", () => {
    expect(distinctKeys(["bg10", "bg2", "bg1"], "exact")).toEqual(["bg1", "bg2", "bg10"]);
  });
});
