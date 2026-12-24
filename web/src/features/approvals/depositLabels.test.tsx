// @vitest-environment jsdom
// The words for a deposits report: the queue, which has no rows, says what the report's page says.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeAll, beforeEach, describe, expect, it } from "vitest";
import { App } from "@/App";
import { actOnApproval, getApproval, listApprovals } from "@/api/approvals";
import { setPrototypeRole } from "@/api/client";
import { commitImport, createImport } from "@/api/imports";
import { resetMock, setMockLatency } from "@/api/mockServer";
import { saveModifications, sendForApproval } from "@/api/reports";
import { extendSecurities, listAllSecurities, patchSecurity } from "@/api/securities";
import type { ReportList, ReportRecord } from "@/api/types";
import { RoleProvider } from "@/auth/role";
import { describeChange, interpretApprovalError, isInterestOnly, reportLabel } from "./approvalFlow";

beforeAll(() => {
  globalThis.ResizeObserver ??= class {
    observe() {}
    unobserve() {}
    disconnect() {}
  } as unknown as typeof ResizeObserver;
});
beforeEach(() => {
  setMockLatency(0);
  resetMock();
  setPrototypeRole("owner");
  window.history.replaceState(null, "", "/");
});
afterEach(cleanup);

const TERMS = {
  extension_period: 3,
  extension_period_unit: "months",
  interest_rate: "12",
  commission_rate: "0",
  tds_flag: false,
} as const;
const deposits = () => listAllSecurities(undefined, "/api/deposits");

describe("what a deposits report is called", () => {
  it("is interest only, or an extension, by whether it moves due dates", () => {
    expect(reportLabel("Monthly", "deposits", false)).toBe("Deposits interest (monthly)");
    expect(reportLabel("Monthly", "deposits", true)).toBe("Deposits: Extend");
    expect(reportLabel("Monthly", "securities", true)).toBe("Extend");
  });

  it.each(["Create", "Update"] as const)("is 'Deposits: %s', and never interest only", (mode) => {
    for (const moves of [false, true]) {
      expect(reportLabel(mode, "deposits", moves)).toBe(`Deposits: ${mode}`);
      expect(isInterestOnly(mode, "deposits", moves)).toBe(false);
    }
  });

  it("never calls a deposit a security", () => {
    const record = {} as ReportRecord;
    expect(describeChange("Delete", record, "deposits")).toBe("Delete the deposit");
    expect(describeChange("Delete", record, "securities")).toBe("Delete the security");
  });

  it("says in the queue what the report's page says", async () => {
    const [a, b] = await deposits();
    const interest = await sendForApproval({
      list_name: "deposits",
      mode: "Monthly",
      interest_rate: "12",
      commission_rate: "0",
      extension_period: 3,
      extension_period_unit: "months",
      tds_flag: false,
      records: [{ reference_id: a!.reference_id }],
    });
    await extendSecurities([b!], TERMS, "/api/deposits");
    const queue = await listApprovals("pending");
    const extension = queue.find((r) => r.list_name === "deposits" && r.report_id !== interest.report_id)!;
    expect(extension.moves_due_dates).toBe(true);
    expect(queue.find((r) => r.report_id === interest.report_id)!.moves_due_dates).toBe(false);

    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <RoleProvider>
          <App />
        </RoleProvider>
      </QueryClientProvider>,
    );
    fireEvent.click(screen.getByTitle("Approvals"));
    const item = await screen.findByRole("button", { name: new RegExp(extension.report_id) });
    expect(item.textContent).toContain("Deposits: Extend");
    expect(screen.getByRole("button", { name: new RegExp(interest.report_id) }).textContent).toContain(
      "Deposits interest (monthly)",
    );
  });
});

describe("Modify on a waiting deposit extension, in the stand-in", () => {
  it.each([
    [90, "3699.00"],
    [0, "0.00"],
  ])("recalculates for %s days and approval writes the new due date", async (period, interest) => {
    const [deposit] = await deposits();
    await patchSecurity(deposit!, { amount: 125000 }, "/api/deposits");
    const [changed] = await deposits();
    await extendSecurities([changed!], TERMS, "/api/deposits");
    const item = (await listApprovals("pending")).find((r) => r.list_name === "deposits")!;
    const report = await getApproval(item.report_id);
    const saved = await saveModifications(report, [
      { record_id: report.records[0]!.id!, extension_period: period, extension_period_unit: "days", tds_flag: true },
    ]);
    const row = saved.records[0]!;
    expect(row.interest_amount).toBe(interest);
    expect(row.post_extension_due_date! > changed!.due_date!).toBe(period > 0);
    expect(saved.moves_due_dates).toBe(true);
    await actOnApproval(saved, "approve");
    const after = (await deposits()).find((d) => d.reference_id === changed!.reference_id)!;
    expect(after.due_date).toBe(row.post_extension_due_date);
  });
});

describe("reverting an approved import replacement", () => {
  it.each<[ReportList, "/api/securities" | "/api/deposits"]>([
    ["securities", "/api/securities"],
    ["deposits", "/api/deposits"],
  ])("is refused for %s and changes nothing", async (list, base) => {
    const rows = () => listAllSecurities(undefined, base);
    const old = (await rows())[0]!;
    const file = `reference_id,borrower_name,borrower_group,depositor_name,amount,giving_date\n${old.reference_id},someone else,g,d,999,2026-05-01`;
    const preview = await createImport(new Blob([file]), "made-up.csv", list);
    const done = await commitImport(preview.import_id, list);
    const reportId = (done as { report_id: string }).report_id;
    await actOnApproval(await getApproval(reportId), "approve");
    const before = await rows();

    const approved = await getApproval(reportId);
    const error = await actOnApproval(approved, "revert").then(
      () => null,
      (e: unknown) => e,
    );
    expect(interpretApprovalError(error, list)).toEqual({
      kind: "refused",
      message: "This kind of report cannot be reverted.",
    });
    expect(await rows()).toEqual(before);
    expect((await getApproval(reportId)).status).toBe("approved");
  });

  it("names the deposit, not a security, when a deposit changed since the approval", async () => {
    const [deposit] = await deposits();
    await extendSecurities([deposit!], TERMS, "/api/deposits");
    const item = (await listApprovals("pending")).find((r) => r.list_name === "deposits")!;
    await actOnApproval(item, "approve");
    const now = (await deposits()).find((d) => d.reference_id === deposit!.reference_id)!;
    await patchSecurity(now, { amount: now.amount + 1 }, "/api/deposits");
    const error = await actOnApproval(await getApproval(item.report_id), "revert").then(
      () => null,
      (e: unknown) => e,
    );
    expect(interpretApprovalError(error, "deposits")).toEqual({
      kind: "refused",
      message: "A deposit changed after the approval, so the revert would overwrite it.",
    });
  });
});
