// @vitest-environment jsdom
// The stand-in server answers a report's lifecycle as the real API does (wave 4, lane DEL; Q117 to
// Q123): `decided_at` and `expires_at` on every summary, and the owner's `DELETE /api/reports/{id}`.
import { beforeEach, describe, expect, it } from "vitest";
import { listApprovals } from "@/api/approvals";
import { ApiError, etagOf, request, setPrototypeRole } from "@/api/client";
import { resetMock, setMockLatency } from "@/api/mockServer";
import { listReports } from "@/api/reports";
import { addMonthsIst } from "@/features/reports/ReportLifecycle";

beforeEach(() => {
  setMockLatency(0);
  resetMock();
  setPrototypeRole("owner");
});

const DAY = 24 * 3_600_000;
const caught = async (promise: Promise<unknown>) =>
  promise.then(
    () => {
      throw new Error("expected the call to be refused");
    },
    (e: unknown) => e as ApiError,
  );

async function oneOf(status: "pending" | "approved" | "rejected") {
  const [first] = await listApprovals(status);
  return first!;
}

describe("expires_at and decided_at on the stand-in's report summaries", () => {
  it("a pending report expires 3 calendar months after it was made, and was not decided", async () => {
    const report = await oneOf("pending");
    expect(report.decided_at ?? null).toBeNull();
    expect(report.expires_at).toBe(addMonthsIst(new Date(report.created_at), 3).toISOString());
  });

  it("a rejected report is deleted 7 days after the decision", async () => {
    const report = await oneOf("rejected");
    expect(report.decided_at).toBeTruthy();
    expect(new Date(report.expires_at!).getTime() - new Date(report.decided_at!).getTime()).toBe(7 * DAY);
  });

  it("an approved report is deleted 6 calendar months after the decision", async () => {
    const report = await oneOf("approved");
    expect(report.expires_at).toBe(addMonthsIst(new Date(report.decided_at!), 6).toISOString());
  });
});

describe("DELETE /api/reports/{id}", () => {
  const del = (id: string, version: number | null) =>
    request(`/api/reports/${id}`, { method: "DELETE", ...(version === null ? {} : { ifMatch: etagOf(version) }) });

  it("an owner deletes a decided report: 204, and it is gone from the approvals and the history", async () => {
    const report = await oneOf("rejected");
    const response = await del(report.report_id, report.row_version);
    expect(response.status).toBe(204);
    expect((await listApprovals("rejected")).map((r) => r.report_id)).not.toContain(report.report_id);
    expect((await listReports("all")).items.map((r) => r.report_id)).not.toContain(report.report_id);
  });

  it("a bookkeeper is 403 before anything else", async () => {
    const report = await oneOf("rejected");
    setPrototypeRole("bookkeeper");
    expect((await caught(del(report.report_id, null))).status).toBe(403);
  });

  it("needs If-Match (428) and a current version (409 edit_conflict)", async () => {
    const report = await oneOf("rejected");
    expect((await caught(del(report.report_id, null))).status).toBe(428);
    const stale = await caught(del(report.report_id, report.row_version + 5));
    expect([stale.status, stale.code]).toEqual([409, "edit_conflict"]);
  });

  it("refuses a pending report: reject it first (409 reject_first)", async () => {
    const report = await oneOf("pending");
    const refused = await caught(del(report.report_id, report.row_version));
    expect([refused.status, refused.code]).toEqual([409, "reject_first"]);
  });

  it("an unknown report is 404", async () => {
    expect((await caught(del("RPT_20260101_999", 1))).status).toBe(404);
  });
});
