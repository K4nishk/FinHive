import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { actOnApproval, getApproval, listApprovals } from "@/api/approvals";
import { ApiError, request, setPrototypeRole } from "@/api/client";
import { extendLoans, listAllLoans, patchLoan, requestBulkDelete, requestPaidOff } from "@/api/loans";
import { putPreferences, getPreferences, rateTurn, recomputeStatuses } from "@/api/account";
import { askFinHive, CANNED_QUESTIONS, resetMock, setMockLatency, simulateOtherEdit } from "@/api/mockServer";
import { conflictLines, interpretApprovalError } from "./approvalFlow";

beforeEach(() => {
  setMockLatency(0);
  resetMock();
  setPrototypeRole("owner");
});
afterEach(() => setPrototypeRole("owner"));

const caught = async (promise: Promise<unknown>) =>
  promise.then(
    () => null,
    (e: unknown) => e,
  );

/** The seed queue: one pending extend and one pending delete, which share a loan. */
async function seedReports() {
  const pending = await listApprovals("pending");
  const extend = pending.find((r) => r.mode === "Monthly")!;
  const del = pending.find((r) => r.mode === "Delete")!;
  return { extend, del };
}

describe("approval conflict flow", () => {
  it("approving a report that shares a loan with another pending one is 409 approval_conflicts, and changes nothing", async () => {
    const { extend } = await seedReports();
    const before = await listAllLoans();
    const outcome = interpretApprovalError(await caught(actOnApproval(extend, "approve")));
    expect(outcome.kind).toBe("conflicts");
    if (outcome.kind !== "conflicts") return;
    expect(outcome.canForce).toBe(true);
    expect(outcome.conflicts.shared_with_pending).toHaveLength(1);
    expect(conflictLines(outcome.conflicts)[0]).toMatch(/^Loan \S+ is also in pending report RPT_\d{8}_\d+\.$/);
    expect(await listAllLoans()).toEqual(before);
    expect((await getApproval(extend.report_id)).status).toBe("pending");
  });

  it("'Approve anyway' (force: true) approves, and says it overrode the conflicts", async () => {
    const { extend } = await seedReports();
    const result = await actOnApproval(extend, "approve", { force: true });
    expect(result).toEqual({ status: "approved", overridden: true });
    const detail = await getApproval(extend.report_id);
    expect(detail.status).toBe("approved");
    expect(detail.row_version).toBeGreaterThan(extend.row_version + 1); // the claim, then the mark
  });

  it("a stale report version is 409 edit_conflict with current_version only", async () => {
    const { extend } = await seedReports();
    const error = await caught(actOnApproval({ ...extend, row_version: extend.row_version + 5 }, "approve"));
    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).code).toBe("edit_conflict");
    expect((error as ApiError).currentVersion).toBe(extend.row_version);
    expect((error as ApiError).conflicts).toBeNull();
    expect(interpretApprovalError(error).kind).toBe("stale");
  });

  it("no If-Match at all is 428", async () => {
    const { extend } = await seedReports();
    const error = await caught(request(`/api/approvals/${extend.report_id}/reject`, { method: "POST" }));
    expect(error).toMatchObject({ status: 428, code: "if_match_required" });
  });

  it("a report that was already decided is 409 not_pending", async () => {
    const { del } = await seedReports();
    const decided = await actOnApproval(del, "reject");
    expect(decided.status).toBe("rejected");
    const again = await getApproval(del.report_id);
    const outcome = interpretApprovalError(await caught(actOnApproval(again, "approve")));
    expect(outcome).toMatchObject({ kind: "refused" });
  });

  it("a rejected report keeps its rows (Q49) and changes no loan", async () => {
    const { del } = await seedReports();
    await actOnApproval(del, "reject");
    const detail = await getApproval(del.report_id);
    expect(detail.status).toBe("rejected");
    expect(detail.records).toHaveLength(2);
    expect((await listAllLoans()).length).toBe(600);
  });

  it("approving a delete removes the loans, and the id is never reused", async () => {
    const { del } = await seedReports();
    const refs = (await getApproval(del.report_id)).records.map((r) => r.reference_id!);
    await actOnApproval(del, "approve", { force: true });
    const loans = await listAllLoans();
    expect(loans).toHaveLength(598);
    expect(loans.some((l) => refs.includes(l.reference_id))).toBe(false);
  });

  it("a paid-off loan blocks an approval and `force` does not help (loans_not_active)", async () => {
    const { extend } = await seedReports();
    const [ref] = (await getApproval(extend.report_id)).records.map((r) => r.reference_id!);
    // Pay one of the loans off behind the report's back: owner approves a paid-off report for it.
    const paid = await requestPaidOff(ref!, {
      paidoff_date: "2026-12-01",
      interest_rate: "2",
      commission_rate: "0",
      tds_flag: false,
    });
    await actOnApproval(await getApproval(paid), "approve", { force: true }); // it shares the loan with `extend`
    const outcome = interpretApprovalError(await caught(actOnApproval(extend, "approve", { force: true })));
    expect(outcome).toMatchObject({ kind: "conflicts", canForce: false });
  });

  it("revert: an approved extend goes back; a paid-off report is refused as paidoff_not_undoable", async () => {
    const approved = (await listApprovals("approved"))[0]!;
    const refs = (await getApproval(approved.report_id)).records.map((r) => r.reference_id!);
    const dueBefore = (await listAllLoans()).find((l) => l.reference_id === refs[0])!.due_date;
    expect((await actOnApproval(approved, "revert")).status).toBe("reverted");
    const dueAfter = (await listAllLoans()).find((l) => l.reference_id === refs[0])!.due_date;
    expect(dueAfter).not.toBe(dueBefore);

    const loans = await listAllLoans();
    const active = loans.find((l) => l.status === "Active" && !refs.includes(l.reference_id))!;
    const id = await requestPaidOff(active.reference_id, {
      paidoff_date: "2026-12-01",
      interest_rate: "2",
      commission_rate: "0",
      tds_flag: false,
    });
    await actOnApproval(await getApproval(id), "approve");
    const outcome = interpretApprovalError(await caught(actOnApproval(await getApproval(id), "revert")));
    expect(outcome).toMatchObject({ kind: "refused" });
    expect((outcome as { message: string }).message).toMatch(/paid-off report cannot be reverted/);
  });

  it("a revert refuses when a loan changed after the approval (changed_since_approval)", async () => {
    const approved = (await listApprovals("approved"))[0]!;
    const [ref] = (await getApproval(approved.report_id)).records.map((r) => r.reference_id!);
    simulateOtherEdit(ref!);
    const error = await caught(actOnApproval(approved, "revert"));
    expect(error).toMatchObject({ status: 409, code: "changed_since_approval" });
  });
});

describe("the grid writes, as wave 3's routes answer them", () => {
  it("a stale edit is 409 edit_conflict, a missing If-Match is 428, and the new version comes back", async () => {
    const [loan] = await listAllLoans();
    simulateOtherEdit(loan!.reference_id);
    const stale = await caught(patchLoan(loan!, { amount: 1 }));
    expect(stale).toMatchObject({ status: 409, code: "edit_conflict", currentVersion: loan!.row_version + 1 });
    const missing = await caught(request(`/api/loans/${loan!.reference_id}`, { method: "PATCH", body: { amount: 1 } }));
    expect(missing).toMatchObject({ status: 428 });
    const fresh = (await listAllLoans()).find((l) => l.reference_id === loan!.reference_id)!;
    const saved = await patchLoan(fresh, { amount: 2_000 });
    expect(saved).toMatchObject({ amount: 2_000, row_version: fresh.row_version + 1 });
  });

  it("an archived (paid-off) loan refuses every write with 409 loan_not_active (Q50)", async () => {
    const archived = (await listAllLoans()).find((l) => l.status === "Paidoff")!;
    expect(await caught(patchLoan(archived, { amount: 1 }))).toMatchObject({ status: 409, code: "loan_not_active" });
    expect(await caught(requestBulkDelete([archived]))).toMatchObject({ code: "loan_not_active" });
    expect(
      await caught(
        extendLoans([archived], {
          extension_period: 1,
          extension_period_unit: "months",
          interest_rate: "12",
          commission_rate: "0",
          tds_flag: false,
        }),
      ),
    ).toMatchObject({ code: "loan_not_active" });
    expect(
      await caught(
        requestPaidOff(archived.reference_id, {
          paidoff_date: "2026-12-01",
          interest_rate: "2",
          commission_rate: "0",
          tds_flag: false,
        }),
      ),
    ).toMatchObject({ code: "loan_not_active" });
  });

  it("bulk delete is 202 and the rows stay; extend is 202 for one loan too (Q74) and the loan waits; several is 202", async () => {
    const loans = (await listAllLoans()).filter((l) => l.status === "Active");
    const accepted = await requestBulkDelete([loans[10]!, loans[11]!]);
    expect(accepted).toMatchObject({ status: "pending" });
    expect(accepted.report_id).toMatch(/^RPT_\d{8}_\d+$/);
    expect((await listAllLoans()).length).toBe(600);

    const one = await extendLoans([loans[12]!], {
      extension_period: 2,
      extension_period_unit: "months",
      interest_rate: "12",
      commission_rate: "0",
      tds_flag: false,
    });
    expect(one.kind).toBe("queued"); // Q74: one loan goes to approval as a report, like several
    expect((await listAllLoans()).find((l) => l.reference_id === loans[12]!.reference_id)).toEqual(loans[12]); // not applied yet
    const many = await extendLoans([loans[13]!, loans[14]!], {
      extension_period: 2,
      extension_period_unit: "months",
      interest_rate: "12",
      commission_rate: "0",
      tds_flag: false,
    });
    expect(many.kind).toBe("queued");
  });

  it("a paid-off request is 201 with a report; the loan stays until it is approved", async () => {
    const loan = (await listAllLoans()).find((l) => l.status === "Active")!;
    const id = await requestPaidOff(loan.reference_id, {
      paidoff_date: "2026-12-01",
      interest_rate: "2",
      commission_rate: "0",
      tds_flag: false,
    });
    expect((await getApproval(id)).mode).toBe("Paidoff");
    expect((await listAllLoans()).find((l) => l.reference_id === loan.reference_id)!.status).toBe("Active");
  });

  it("preferences: a person with no row reads v0, and the first PUT names If-Match v0", async () => {
    const first = await getPreferences();
    expect(first).toEqual({ theme: "dark", status_colours: {}, row_version: 0 });
    const saved = await putPreferences(first, {
      theme: "light",
      status_colours: { Active: { background: "#AABBCC", text: "#112233", bold: false } },
    });
    expect(saved.row_version).toBe(1);
    expect(saved.status_colours?.Active).toEqual({ background: "#aabbcc", text: "#112233", bold: false });
    expect(await caught(putPreferences(first, { theme: "dark" }))).toMatchObject({
      status: 409,
      code: "edit_conflict",
    });
    expect(
      await caught(
        putPreferences(saved, {
          theme: "dark",
          status_colours: { Active: { background: "red", text: "#000000", bold: true } },
        }),
      ),
    ).toMatchObject({ status: 422 });
  });

  it("recompute reports how many loans changed, and a second run changes none", async () => {
    const first = await recomputeStatuses();
    expect(first.changed).toBeGreaterThan(0);
    expect(await recomputeStatuses()).toEqual({ changed: 0 });
  });

  it("feedback: only an answered turn can be rated; a note only comes with a thumbs down, up to 1,000 characters", async () => {
    const answered = await askFinHive(CANNED_QUESTIONS[0]);
    const abstained = await askFinHive(CANNED_QUESTIONS[4]);
    expect(answered.state).toBe("answered");
    expect(abstained.state).toBe("abstained");
    await expect(rateTurn(answered.turn_id, { rating: "up" })).resolves.toBeUndefined();
    await expect(rateTurn(answered.turn_id, { rating: "down", note: "x".repeat(1000) })).resolves.toBeUndefined();
    expect(await caught(rateTurn(answered.turn_id, { rating: "down", note: "x".repeat(1001) }))).toMatchObject({
      status: 422,
    });
    expect(await caught(rateTurn(answered.turn_id, { rating: "up", note: "why" }))).toMatchObject({ status: 422 });
    expect(await caught(rateTurn(abstained.turn_id, { rating: "up" }))).toMatchObject({ status: 404 });
    expect(await caught(rateTurn("no-such-turn", { rating: "up" }))).toMatchObject({ status: 404 });
  });
});
