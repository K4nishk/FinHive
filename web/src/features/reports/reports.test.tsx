// @vitest-environment jsdom
// Modify, the Reports tab, the Extend dialog and the print view, against the mock server.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "@/App";
import { actOnApproval, getApproval, listApprovals } from "@/api/approvals";
import { ApiError, request, setPrototypeRole } from "@/api/client";
import { listAllLoans } from "@/api/loans";
import { resetMock, setMockLatency } from "@/api/mockServer";
import { calculate, saveModifications, sendForApproval } from "@/api/reports";
import type { CalculatorBody, ReportDetail, RowEdit } from "@/api/types";
import { RoleProvider } from "@/auth/role";
import { ExtendDialog } from "@/features/loans/ActionDialogs";
import { calcRow, showMoney, totalsOf } from "@/lib/money";
import { formatDate } from "@/lib/utils";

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
});
afterEach(() => {
  cleanup();
  setPrototypeRole("owner");
});

const caught = async (promise: Promise<unknown>) =>
  promise.then(
    () => null,
    (e: unknown) => e,
  );

function renderApp() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <RoleProvider>
        <App />
      </RoleProvider>
    </QueryClientProvider>,
  );
}

async function openScreen(name: "Approvals" | "Reports") {
  renderApp();
  await screen.findByText("Showing 600 of 600 loans", {}, { timeout: 5000 });
  fireEvent.click(screen.getByRole("button", { name }));
}

/** The seed's pending three-loan extension: its rows are months, no TDS. */
async function seedExtension(): Promise<ReportDetail> {
  const item = (await listApprovals("pending")).find((r) => r.mode === "Monthly" && r.record_count === 3)!;
  return getApproval(item.report_id);
}

async function openReport(id: string) {
  fireEvent.click(await screen.findByRole("button", { name: new RegExp(id) }));
  await screen.findByRole("heading", { name: id });
}

const button = (name: string | RegExp) => screen.getByRole("button", { name }) as HTMLButtonElement;
const type = (label: string, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } });

describe("Modify, as a draft", () => {
  it("shows new figures at once, saves every changed row together, and shows old -> new, Modified by, and Both", async () => {
    const report = await seedExtension();
    const [a, b] = report.records;
    await openScreen("Approvals");
    await openReport(report.report_id);
    expect(screen.getByTestId("totals-row")).toBeTruthy();
    expect(screen.getByRole("region", { name: `Rows of ${report.report_id}` }).className).toMatch(/overflow-auto/); // sideways scroll in its own box

    fireEvent.click(button(/Modify/));
    expect(button(/Approve/).disabled).toBe(true);
    expect(button(/Reject/).disabled).toBe(true);
    type(`Period for ${a!.reference_id}`, "10");
    fireEvent.change(screen.getByLabelText(`Unit for ${a!.reference_id}`), { target: { value: "days" } });
    const preview = calcRow({
      amount: a!.amount,
      interestRate: a!.interest_rate,
      commissionRate: "0",
      tds: false,
      period: 10,
      unit: "days",
      giving: a!.giving_date,
      due: a!.due_date,
    });
    const rowEl = document.querySelector(`tr[data-record="${a!.reference_id}"]`) as HTMLElement;
    expect(rowEl.textContent).toContain(showMoney(preview.interest)); // before anything is saved
    expect(rowEl.textContent).toContain(formatDate(preview.newDue));
    expect((await getApproval(report.report_id)).records[0]!.extension_period).toBe(3); // nothing sent yet

    type(`Period for ${b!.reference_id}`, "0");
    expect(screen.getAllByText("Same day").length).toBeGreaterThan(0);
    fireEvent.click(button(/Save changes/));

    await screen.findByTestId("modified-by");
    expect(screen.getByTestId("modified-by").textContent).toMatch(/^Modified by Owner, /);
    expect(screen.getByLabelText("Report mode").textContent).toBe("Both");
    expect(document.querySelector(`tr[data-record="${a!.reference_id}"]`)!.textContent).toContain("3 months → 10 days");
    expect(document.querySelector(`tr[data-record="${b!.reference_id}"]`)!.textContent).toContain(
      "3 months → Same day",
    );
    expect(button(/Approve/).disabled).toBe(false);
    const saved = await getApproval(report.report_id);
    expect(saved.mode).toBe("Both");
    expect(saved.records[0]).toMatchObject({
      extension_period: 10,
      extension_period_unit: "days",
      interest_amount: preview.interest,
    });
  });

  it("Cancel drops the draft: nothing is saved and Approve works again", async () => {
    const report = await seedExtension();
    await openScreen("Approvals");
    await openReport(report.report_id);
    fireEvent.click(button(/Modify/));
    type(`Period for ${report.records[0]!.reference_id}`, "5");
    fireEvent.click(button("Cancel"));
    expect(screen.queryByLabelText(`Period for ${report.records[0]!.reference_id}`)).toBeNull();
    expect(button(/Approve/).disabled).toBe(false);
    const after = await getApproval(report.report_id);
    expect(after.records[0]!.extension_period).toBe(3);
    expect(after.modified_by).toBeNull();
  });

  it("Approve and Reject stay disabled while a draft is open, even with no change yet", async () => {
    const report = await seedExtension();
    await openScreen("Approvals");
    await openReport(report.report_id);
    expect(button(/Approve/).disabled).toBe(false);
    fireEvent.click(button(/Modify/));
    expect(button(/Approve/).disabled).toBe(true);
    expect(button(/Reject/).disabled).toBe(true);
  });

  it("Interest % and Comm % are locked in Modify; ticking TDS changes only that row's TDS amount and cheque", async () => {
    const report = await seedExtension();
    const rec = report.records[0]!;
    const ref = rec.reference_id!;
    await openScreen("Approvals");
    await openReport(report.report_id);
    fireEvent.click(button(/Modify/));
    expect(screen.queryByLabelText(`Commission rate for ${ref}`)).toBeNull(); // no input: the rate is shown, not editable
    expect(screen.queryByLabelText(`Interest rate for ${ref}`)).toBeNull();
    const rowEl = () => document.querySelector(`tr[data-record="${ref}"]`)!;
    const cells = () => [...rowEl().querySelectorAll("td")].map((c) => c.textContent);
    const before = cells();
    fireEvent.click(screen.getByLabelText(`TDS for ${ref}`));
    expect(screen.queryByLabelText(`Commission rate for ${ref}`)).toBeNull();
    const after = cells();
    const changed = after.map((c, i) => (c !== before[i] ? i : -1)).filter((i) => i >= 0);
    expect(changed).toEqual([15, 16]); // TDS Amt and CHQ Amt only: not Comm %, Interest or Commission
    expect(button(/Save changes/).disabled).toBe(false); // nothing about commission blocks the save
  });

  it("a note shows above 30 days and does not block the save", async () => {
    const report = await seedExtension();
    const ref = report.records[0]!.reference_id!;
    await openScreen("Approvals");
    await openReport(report.report_id);
    fireEvent.click(button(/Modify/));
    fireEvent.change(screen.getByLabelText(`Unit for ${ref}`), { target: { value: "days" } });
    type(`Period for ${ref}`, "45");
    expect(screen.getByText("more than a month: check the unit?")).toBeTruthy();
    expect(button(/Save changes/).disabled).toBe(false);
  });

  it("someone else's edit makes Save a 409: nothing is saved and the draft is kept", async () => {
    const report = await seedExtension();
    const ref = report.records[0]!.reference_id!;
    await openScreen("Approvals");
    await openReport(report.report_id);
    fireEvent.click(button(/Modify/));
    type(`Period for ${ref}`, "7");
    fireEvent.click(button(/Simulate someone else/));
    fireEvent.click(button(/Save changes/));
    await waitFor(() =>
      expect(
        screen.getAllByRole("alert").some((a) => /Someone else changed this report/.test(a.textContent ?? "")),
      ).toBe(true),
    );
    expect((await getApproval(report.report_id)).records[0]!.extension_period).toBe(3);
    expect((screen.getByLabelText(`Period for ${ref}`) as HTMLInputElement).value).toBe("7");
  });
});

describe("Modify: who may, and on which reports", () => {
  async function asRole(role: "bookkeeper" | "viewer") {
    const report = await seedExtension();
    await openScreen("Approvals");
    await openReport(report.report_id);
    expect(screen.queryByRole("button", { name: /Modify/ })).not.toBeNull(); // the owner has it
    await act(async () => {
      fireEvent.change(screen.getByLabelText("Prototype role"), { target: { value: role } });
    });
  }

  it("a viewer has no Modify and no Approve", async () => {
    await asRole("viewer");
    expect(screen.queryByRole("button", { name: /Modify/ })).toBeNull();
    expect(screen.queryByRole("button", { name: /Approve/ })).toBeNull();
  });

  it("a bookkeeper has Modify but no Approve or Reject", async () => {
    await asRole("bookkeeper");
    expect(screen.queryByRole("button", { name: /Modify/ })).not.toBeNull();
    expect(screen.queryByRole("button", { name: /Approve/ })).toBeNull();
    expect(screen.queryByRole("button", { name: /Reject/ })).toBeNull();
  });

  it("the batch route refuses a viewer (403), and a Delete or Replace report (409)", async () => {
    const report = await seedExtension();
    setPrototypeRole("viewer");
    expect(await caught(saveModifications(report, [edit(report, 0, { extension_period: 2 })]))).toMatchObject({
      status: 403,
    });
    setPrototypeRole("bookkeeper");
    const del = (await listApprovals("pending")).find((r) => r.mode === "Delete")!;
    expect(
      await caught(
        saveModifications(await getApproval(del.report_id), [
          { record_id: 1, extension_period: 1, extension_period_unit: "months", tds_flag: false, commission_rate: "0" },
        ]),
      ),
    ).toMatchObject({
      status: 409,
      code: "mode_not_modifiable",
    });
  });
});

function edit(report: ReportDetail, index: number, change: Partial<RowEdit> = {}): RowEdit {
  const r = report.records[index]!;
  return {
    record_id: r.id!,
    extension_period: r.extension_period,
    extension_period_unit: r.extension_period_unit,
    tds_flag: r.tds_flag,
    commission_rate: r.commission_rate,
    ...change,
  };
}

describe("the batch save, on the server", () => {
  it("is all or nothing: one bad row and no row changes", async () => {
    const report = await seedExtension();
    const error = await caught(
      saveModifications(report, [
        edit(report, 0, { extension_period: 5 }),
        edit(report, 1, { extension_period: 1000 }),
      ]),
    );
    expect(error).toMatchObject({ status: 422 });
    const after = await getApproval(report.report_id);
    expect(after.records.map((r) => r.extension_period)).toEqual([3, 3, 3]);
    expect(after.row_version).toBe(report.row_version);
    expect(after.modified_by).toBeNull();
  });

  it("takes If-Match on the report: a stale version is 409 edit_conflict, none is 428", async () => {
    const report = await seedExtension();
    const stale = await caught(
      saveModifications({ ...report, row_version: report.row_version + 3 }, [edit(report, 0, { extension_period: 5 })]),
    );
    expect(stale).toBeInstanceOf(ApiError);
    expect(stale).toMatchObject({ status: 409, code: "edit_conflict", currentVersion: report.row_version });
    const none = await caught(
      request(`/api/reports/${report.report_id}/records`, { method: "PUT", body: { rows: [edit(report, 0)] } }),
    );
    expect(none).toMatchObject({ status: 428 });
    expect((await getApproval(report.report_id)).records[0]!.extension_period).toBe(3);
  });

  it("works every figure out again; commission stands whatever TDS says and its rate is locked; mixed units relabel the report Both", async () => {
    const report = await seedExtension();
    const saved = await saveModifications(report, [
      edit(report, 0, { extension_period: 10, extension_period_unit: "days" }),
      edit(report, 1, { tds_flag: true, commission_rate: "1" }),
    ]);
    expect(saved.mode).toBe("Both");
    const [first, second, third] = saved.records;
    const a = report.records[0]!;
    const expectA = calcRow({
      amount: a.amount,
      interestRate: "2",
      commissionRate: "0",
      tds: false,
      period: 10,
      unit: "days",
      giving: a.giving_date,
      due: a.due_date,
    });
    expect(first).toMatchObject({
      interest_amount: expectA.interest,
      commission_amount: "0.00",
      tds_amount: "0.00",
      chq_amount: expectA.cheque,
      post_extension_due_date: expectA.newDue,
      post_extension_giving_date: a.due_date,
    });
    expect(second!.tds_amount).not.toBe("0.00");
    expect(second!.commission_rate).toBe(report.records[1]!.commission_rate); // locked: the edit's "1" is ignored
    expect(second!.commission_amount).toBe(report.records[1]!.commission_amount); // TDS never moves the commission
    expect(third!.changed_from).toBeUndefined(); // an untouched row carries no mark
    expect(first!.changed_from).toMatchObject({ extension_period: 3, extension_period_unit: "months" });
    expect(saved.modified_by).toBe("Owner");
  });

  it("a 0-day row, once approved, leaves its loan's dates, status and version alone; the others change", async () => {
    const report = await seedExtension();
    const [zero, other] = report.records.map((r) => r.reference_id!);
    const loansBefore = new Map((await listAllLoans()).map((l) => [l.reference_id, l]));
    const saved = await saveModifications(report, [edit(report, 0, { extension_period: 0 })]);
    expect(saved.records[0]).toMatchObject({
      interest_amount: "0.00",
      commission_amount: "0.00",
      tds_amount: "0.00",
      chq_amount: "0.00",
      post_extension_due_date: report.records[0]!.due_date,
    });
    await actOnApproval(saved, "approve", { force: true }); // the seed's three-loan report shares a loan with a deletion
    const loansAfter = new Map((await listAllLoans()).map((l) => [l.reference_id, l]));
    expect(loansAfter.get(zero!)).toEqual(loansBefore.get(zero!)); // dates, status, row_version: untouched
    expect(loansAfter.get(other!)!.due_date).not.toBe(loansBefore.get(other!)!.due_date);
  });
});

describe("the Reports tab", () => {
  it("the calculator works rows and totals out live, and Send for approval makes a pending report", async () => {
    await openScreen("Reports");
    const picks = await screen.findAllByRole("checkbox", { name: /^Pick / });
    const firstTwo = (await listAllLoans()).filter((l) => l.status !== "Paidoff").slice(0, 2);
    fireEvent.click(picks[0]!);
    fireEvent.click(picks[1]!);
    const rows = firstTwo.map((l) =>
      calcRow({
        amount: l.amount,
        interestRate: "2",
        commissionRate: "0",
        tds: false,
        period: 3,
        unit: "months",
        giving: l.giving_date,
        due: l.due_date,
      }),
    );
    const expected = totalsOf(
      firstTwo.map((l, i) => ({
        amount: l.amount,
        interest: rows[i]!.interest,
        commission: rows[i]!.commission,
        tds: rows[i]!.tds,
        cheque: rows[i]!.cheque,
      })),
    );
    const totals = await screen.findByTestId("totals-row");
    await waitFor(() => expect(screen.getByTestId("totals-row").textContent).toContain(showMoney(expected.interest)));
    expect(totals).toBeTruthy();

    fireEvent.click(button(/Send for approval/));
    await screen.findByRole("status");
    const sent = (await listApprovals("pending")).find(
      (r) => r.record_count === 2 && r.mode === "Monthly" && r.actor === "FORM",
    )!;
    expect(sent).toBeTruthy();
    expect((await getApproval(sent.report_id)).records.map((r) => r.reference_id)).toEqual(
      firstTwo.map((l) => l.reference_id),
    );
    expect(screen.getByRole("status").textContent).toContain(sent.report_id);
    // and it shows in the history, pending
    await waitFor(() =>
      expect(within(screen.getByRole("group", { name: "History" })).getByText(sent.report_id)).toBeTruthy(),
    );
  });

  it("period 0 is not allowed when creating a report (Q67): a message, no Send, and the server says 422", async () => {
    await openScreen("Reports");
    fireEvent.click((await screen.findAllByRole("checkbox", { name: /^Pick / }))[0]!);
    type("Period", "0");
    expect(screen.getByRole("alert").textContent).toMatch(/Period must be 1 to 999/);
    expect(button(/Send for approval/).disabled).toBe(true);
    const ref = (await listAllLoans())[0]!.reference_id;
    const body: CalculatorBody = {
      mode: "Monthly",
      interest_rate: "2",
      commission_rate: "0",
      extension_period: 0,
      extension_period_unit: "months",
      tds_flag: false,
      records: [{ reference_id: ref }],
    };
    expect(await caught(calculate(body))).toMatchObject({ status: 422 });
    expect(await caught(sendForApproval(body))).toMatchObject({ status: 422 });
  });

  it("Both takes a unit per row, and Commission % is always shown, with or without TDS (Q77)", async () => {
    await openScreen("Reports");
    const picks = await screen.findAllByRole("checkbox", { name: /^Pick / });
    expect(screen.getByLabelText("Commission %")).toBeTruthy();
    fireEvent.click(screen.getByLabelText("TDS"));
    expect(screen.getByLabelText("Commission %")).toBeTruthy();
    fireEvent.click(screen.getByLabelText("TDS"));
    expect(screen.getByLabelText("Commission %")).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Mode"), { target: { value: "Both" } });
    fireEvent.click(picks[0]!);
    fireEvent.click(picks[1]!);
    const ref = (await listAllLoans()).filter((l) => l.status !== "Paidoff")[1]!.reference_id;
    fireEvent.change(screen.getByLabelText(`Unit for ${ref}`), { target: { value: "days" } });
    await waitFor(() => expect(document.querySelector(`tr[data-record="${ref}"]`)?.textContent).toContain("3 days"));
    fireEvent.click(button(/Send for approval/));
    await screen.findByRole("status");
    const sent = (await listApprovals("pending")).find((r) => r.record_count === 2 && r.mode === "Both")!;
    expect((await getApproval(sent.report_id)).records.map((r) => r.extension_period_unit)).toEqual(["months", "days"]);
  });

  it("the history filters by status and opens a report read-only, with Print", async () => {
    await openScreen("Reports");
    const history = within(await screen.findByRole("group", { name: "History" }));
    await history.findAllByText(/^RPT_/);
    const everything = (await listApprovals()).length;
    expect(history.getAllByRole("listitem")).toHaveLength(everything);
    fireEvent.click(history.getByRole("tab", { name: "Approved" }));
    const approved = (await listApprovals("approved"))[0]!;
    await waitFor(() => expect(history.getAllByRole("listitem")).toHaveLength(1));
    fireEvent.click(await history.findByRole("button", { name: new RegExp(approved.report_id) }));
    expect(await history.findByText("Read-only")).toBeTruthy();
    expect(screen.queryByLabelText(/^Period for /)).toBeNull(); // no inputs: read-only
    expect(history.getByRole("button", { name: /Print/ })).toBeTruthy();
  });

  it("a viewer sees the history but no calculator", async () => {
    await openScreen("Reports");
    await act(async () => {
      fireEvent.change(screen.getByLabelText("Prototype role"), { target: { value: "viewer" } });
    });
    expect(screen.queryByRole("group", { name: "Calculator" })).toBeNull();
    expect(screen.getByRole("group", { name: "History" })).toBeTruthy();
  });
});

describe("the Extend dialog (Q73, Q74)", () => {
  const loan = { reference_id: "2025_01_001", due_date: "2025-04-01", giving_date: "2025-01-01" } as never;

  it("has Interest %, Commission %, Period, Unit and TDS; Commission % is always shown and sent, TDS or not (Q77)", () => {
    const onSubmit = vi.fn();
    render(<ExtendDialog loans={[loan]} onOpenChange={() => undefined} onSubmit={onSubmit} busy={false} />);
    expect(screen.getByText("Interest %")).toBeTruthy();
    expect(screen.getByText("Commission %")).toBeTruthy();
    fireEvent.change(screen.getByRole("spinbutton", { name: /Commission/ }), { target: { value: "1" } });
    fireEvent.click(screen.getByRole("button", { name: "Send for approval" }));
    expect(onSubmit).toHaveBeenLastCalledWith(expect.objectContaining({ tds_flag: false, commission_rate: "1" }));
    fireEvent.click(screen.getByLabelText("TDS"));
    expect(screen.getByText("Commission %")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Send for approval" }));
    expect(onSubmit).toHaveBeenLastCalledWith(expect.objectContaining({ tds_flag: true, commission_rate: "1" }));
    fireEvent.change(screen.getByRole("spinbutton", { name: /Commission/ }), { target: { value: "" } });
    expect((screen.getByRole("button", { name: "Send for approval" }) as HTMLButtonElement).disabled).toBe(true); // a rate is needed
  });
});

describe("the print view (rules 15 and 16)", () => {
  async function modifiedPending(): Promise<ReportDetail> {
    const report = await seedExtension();
    return saveModifications(report, [
      edit(report, 0, { extension_period: 0 }),
      edit(report, 1, { extension_period: 10, extension_period_unit: "days" }),
    ]);
  }

  it("a pending report prints 'Pending approval: not final', a Same day row with no new interest or commission, and an asterisk with its footnote", async () => {
    const report = await modifiedPending();
    await openScreen("Approvals");
    await openReport(report.report_id);
    fireEvent.click(button(/^Print/));
    const sheet = within(await screen.findByRole("article", { name: "Loan interest report" }));
    expect(sheet.getByText("Pending approval: not final")).toBeTruthy();
    expect(sheet.getByText("Created", { selector: "dt" })).toBeTruthy();
    expect(sheet.getByText(/Last modified/)).toBeTruthy();
    const zero = report.records[0]!;
    const zeroRow = document.querySelector(`.print-sheet tr[data-record="${zero.reference_id}"]`)!;
    expect(zeroRow.textContent).toContain("Same day");
    expect(zeroRow.textContent).toContain("0.00");
    expect(sheet.getByText(/Same day: no new interest or commission/)).toBeTruthy();
    expect(zeroRow.textContent).toContain(formatDate(zero.due_date)); // dates unchanged
    expect(zeroRow.textContent).toContain("*");
    expect(sheet.getByText("* changed after the report was made")).toBeTruthy();
    const untouched = document.querySelector(`.print-sheet tr[data-record="${report.records[2]!.reference_id}"]`)!;
    expect(untouched.textContent).not.toContain("*");
    expect(sheet.getByText("Totals")).toBeTruthy();
  });

  it("an approved report has no pending banner and says who approved it", async () => {
    const report = await modifiedPending();
    await actOnApproval(report, "approve", { force: true });
    await openScreen("Approvals");
    fireEvent.click(screen.getByRole("tab", { name: "Approved" }));
    await openReport(report.report_id);
    fireEvent.click(button(/^Print/));
    const sheet = within(await screen.findByRole("article", { name: "Loan interest report" }));
    expect(sheet.queryByText("Pending approval: not final")).toBeNull();
    expect(sheet.getByText("Approved", { selector: "dt" }).nextElementSibling!.textContent).toMatch(/^Owner, /);
  });

  it("Print calls window.print inside try/catch; a blocked preview frame gets a plain line", async () => {
    const report = await modifiedPending();
    await openScreen("Approvals");
    await openReport(report.report_id);
    fireEvent.click(button(/^Print/));
    const overlay = within(await screen.findByRole("dialog", { name: `Print ${report.report_id}` }));
    expect(overlay.getByText(/The preview frame blocks printing; the real app prints/)).toBeTruthy();
    const print = vi.fn();
    window.print = print;
    fireEvent.click(overlay.getByRole("button", { name: /Print/ }));
    expect(print).toHaveBeenCalledTimes(1);
    window.print = () => {
      throw new Error("blocked");
    };
    fireEvent.click(overlay.getByRole("button", { name: /Print/ }));
    expect(overlay.getByRole("status").textContent).toMatch(/blocked printing/);
  });
});
