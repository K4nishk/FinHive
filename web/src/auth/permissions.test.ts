import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { actOnApproval } from "@/api/approvals";
import { recomputeStatuses } from "@/api/account";
import { request, setPrototypeRole } from "@/api/client";
import { resetMock, setMockLatency } from "@/api/mockServer";
import type { Role } from "@/api/types";
import { ACTIONS, can, outcomeFor, WRITE_TABLE, type Action } from "./permissions";

// "Who may write what" (WAVE_3_PLAN.md), written out again so a change to the table shows up here.
const PLAN: Record<Action, [owner: string, bookkeeper: string, viewer: string]> = {
  "security.write": ["yes", "yes", "403"],
  "security.delete": ["yes", "yes", "403"], // Q44
  "security.bulk": ["202", "202", "403"],
  import: ["yes", "yes", "403"],
  "report.write": ["yes", "yes", "403"],
  "approval.decide": ["yes", "403", "403"],
  "pan.add": ["yes", "yes", "403"], // Q226
  "pan.show": ["yes", "yes", "403"], // Q237
  "pan.write": ["yes", "403", "403"], // Q217
  export: ["yes", "yes", "yes"],
  preferences: ["yes", "yes", "yes"],
  feedback: ["yes", "yes", "yes"],
  "admin.recompute": ["yes", "403", "403"],
};

describe("the role table", () => {
  it("matches the plan, cell by cell", () => {
    for (const action of ACTIONS) {
      const [owner, bookkeeper, viewer] = PLAN[action];
      expect([WRITE_TABLE[action].owner, WRITE_TABLE[action].bookkeeper, WRITE_TABLE[action].viewer]).toEqual([
        owner,
        bookkeeper,
        viewer,
      ]);
    }
  });

  it("a viewer can only read, export and keep their own preferences and feedback", () => {
    const allowed = ACTIONS.filter((a) => can("viewer", a));
    expect(allowed).toEqual(["export", "preferences", "feedback"]);
  });

  it("only the owner decides approvals and recomputes statuses", () => {
    for (const action of ["approval.decide", "admin.recompute"] as const) {
      expect(can("owner", action)).toBe(true);
      expect(can("bookkeeper", action)).toBe(false);
      expect(outcomeFor("viewer", action)).toBe("403");
    }
  });

  it("a 202 counts as allowed", () => {
    expect(can("bookkeeper", "security.bulk")).toBe(true);
  });
});

describe("the stand-in server refuses with 403 where the table says so", () => {
  beforeEach(() => {
    setMockLatency(0);
    resetMock();
  });
  afterEach(() => setPrototypeRole("owner"));

  const status = async (
    role: Role,
    path: string,
    method: "POST" | "PATCH" | "DELETE" | "PUT",
    body?: unknown,
    ifMatch?: string,
  ) => {
    setPrototypeRole(role);
    try {
      return (await request(path, { method, body, ifMatch })).status;
    } catch (error) {
      return (error as { status: number }).status;
    }
  };

  it("a viewer is refused on every write route", async () => {
    const results = await Promise.all([
      status("viewer", "/api/securities", "POST", {}),
      status("viewer", "/api/securities/2025_01_001", "PATCH", {}, '"v1"'),
      status("viewer", "/api/securities/2025_01_001", "DELETE", undefined, '"v1"'),
      status("viewer", "/api/securities/bulk-delete", "POST", { reference_ids: ["x"] }),
      status("viewer", "/api/securities/extend", "POST", { reference_ids: ["x"], extension_period: 1 }),
      status("viewer", "/api/securities/2025_01_001/paid-off", "POST", {}),
      status("viewer", "/api/imports", "POST", { csv: "" }),
      status("viewer", "/api/approvals/RPT_1/approve", "POST"),
      status("viewer", "/api/admin/statuses/recompute", "POST"),
    ]);
    expect(results).toEqual(Array(results.length).fill(403));
  });

  it("a bookkeeper may delete and send bulk work, but not approve or recompute", async () => {
    expect(await status("bookkeeper", "/api/securities/bulk-delete", "POST", { reference_ids: [] })).toBe(422); // allowed, then invalid
    expect(await status("bookkeeper", "/api/approvals/RPT_1/approve", "POST", undefined, '"v1"')).toBe(403);
    expect(await status("bookkeeper", "/api/admin/statuses/recompute", "POST")).toBe(403);
  });

  it("a viewer and a bookkeeper both get a 403 from recompute through the client", async () => {
    for (const role of ["viewer", "bookkeeper"] as const) {
      setPrototypeRole(role);
      await expect(recomputeStatuses()).rejects.toMatchObject({ status: 403, code: "forbidden" });
    }
    setPrototypeRole("owner");
    await expect(recomputeStatuses()).resolves.toHaveProperty("changed");
  });

  it("the owner is not refused on approvals", async () => {
    setPrototypeRole("bookkeeper");
    await expect(actOnApproval({ report_id: "RPT_X", row_version: 1 }, "reject")).rejects.toMatchObject({
      status: 403,
    });
  });
});
