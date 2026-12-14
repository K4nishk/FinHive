// @vitest-environment jsdom
// Modify, the Reports tab, the Extend dialog and the print view, against the stand-in server (which
// answers as the real API's snapshot does: filters for the calculator, `records` for a report,
// `modified_by_role`, `original_*`).
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "@/App";
import { actOnApproval, getApproval, listApprovals } from "@/api/approvals";
import { ApiError, request, setPrototypeRole, setTransportForTests } from "@/api/client";
import { listAllLoans } from "@/api/loans";
import { mockFetch, resetMock, setMockLatency } from "@/api/mockServer";
import { calculate, listReports, saveModifications, sendForApproval } from "@/api/reports";
import type { CalculatorBody, ReportDetail, RowEdit } from "@/api/types";
import { RoleProvider } from "@/auth/role";
import { ExtendDialog } from "@/features/loans/ActionDialogs";
import { printIdOf } from "@/lib/route";
import { calcRow, showMoney, totalsOf } from "@/lib/money";
import { formatDate } from "@/lib/utils";
import { ReportPrintPage } from "./ReportPrintPage";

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
afterEach(() => {
  cleanup();
  setTransportForTests(null);
  setPrototypeRole("owner");
});

const caught = async (promise: Promise<unknown>) =>
  promise.then(
    () => null,
    (e: unknown) => e,
  );

function wrap(children: React.ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return (
    <QueryClientProvider client={client}>
      <RoleProvider>{children}</RoleProvider>
    </QueryClientProvider>
  );
}
const renderApp = () => render(wrap(<App />));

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
const rowOf = (ref: string) => document.querySelector(`tr[data-record="${ref}"]`) as HTMLElement;

describe("Modify, as a draft", () => {
  it("shows the server's new figures at once, saves every changed row in ONE request, and shows old -> new, Modified by <role>, and Both", async () => {
    const report = await seedExtension();
    const [a, b] = report.records;
    await openScreen("Approvals");
    await openReport(report.report_id);
    expect(screen.getByTestId("totals-row")).toBeTruthy();
    expect(screen.getByRole("region", { name: `Rows of ${report.report_id}` }).className).toMatch(/overflow-auto/); // sideways scroll in its own box

    const sent: string[] = [];
    setTransportForTests((input, init) => {
      sent.push(`${init?.method ?? "GET"} ${input}`);
      return mockFetch(input, init);
    });
    fireEvent.click(button(/Modify/));
    type(`Period for ${a!.reference_id}`, "10");
    fireEvent.change(screen.getByLabelText(`Unit for ${a!.reference_id}`), { target: { value: "days" } });
    const preview = calcRow({
      amount: a!.amount,
      interestRate: a!.interest_rate,
      commissionRate: a!.commission_rate,
      tds: false,
      period: 10,
      unit: "days",
      giving: a!.giving_date,
      due: a!.due_date,
    });
    // The figures come from POST /api/calculations, before anything is saved.
    await waitFor(() => expect(rowOf(a!.reference_id!).textContent).toContain(showMoney(preview.interest)));
    expect(rowOf(a!.reference_id!).textContent).toContain(formatDate(preview.newDue));
    expect(sent.filter((s) => s.startsWith("POST /api/calculations")).length).toBeGreaterThan(0);
    expect(sent.some((s) => s.startsWith("PUT "))).toBe(false); // nothing saved yet
    expect((await getApproval(report.report_id)).records[0]!.extension_period).toBe(3);

    type(`Period for ${b!.reference_id}`, "0");
    expect(screen.getAllByText("Same day").length).toBeGreaterThan(0);
    await waitFor(() => expect(button(/Save changes/).disabled).toBe(false));
    fireEvent.click(button(/Save changes/));

    await screen.findByTestId("modified-by");
    expect(sent.filter((s) => s.startsWith("PUT ")).length).toBe(1); // every changed row in one request
    expect(screen.getByTestId("modified-by").textContent).toMatch(
      /^Modified by owner, \d{2} [A-Z][a-z]{2} \d{2}:\d{2}$/,
    );
    expect(screen.getByTestId("modified-by").textContent).not.toMatch(/@|user/i); // a role, never an email or an id
    expect(screen.getByLabelText("Report mode").textContent).toBe("Both"); // the label the server sent (Q103)
    expect(rowOf(a!.reference_id!).textContent).toContain("3 months → 10 days");
    expect(rowOf(b!.reference_id!).textContent).toContain("3 months → Same day");
    expect(button(/Approve/).disabled).toBe(false);
    const saved = await getApproval(report.report_id);
    expect(saved.mode).toBe("Both");
    expect(saved.records[0]).toMatchObject({
      extension_period: 10,
      extension_period_unit: "days",
      interest_amount: preview.interest,
      original_period: 3,
      original_unit: "months",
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
    expect(after.modified_by_role).toBeNull();
  });

  it("Q81: Approve and Reject turn off only while the draft holds an unsaved change", async () => {
    const report = await seedExtension();
    const ref = report.records[0]!.reference_id!;
    await openScreen("Approvals");
    await openReport(report.report_id);
    fireEvent.click(button(/Modify/));
    expect(button(/Approve/).disabled).toBe(false); // an open draft with no change leaves them on
    expect(button(/Reject/).disabled).toBe(false);
    type(`Period for ${ref}`, "5");
    expect(button(/Approve/).disabled).toBe(true);
    expect(button(/Reject/).disabled).toBe(true);
    type(`Period for ${ref}`, "3"); // back to what it was: no change left
    expect(button(/Approve/).disabled).toBe(false);
    expect(button(/Reject/).disabled).toBe(false);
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
    const cells = () => [...rowOf(ref).querySelectorAll("td")].map((c) => c.textContent);
    const before = cells();
    fireEvent.click(screen.getByLabelText(`TDS for ${ref}`));
    await waitFor(() => {
      const now = cells();
      expect(now.map((c, i) => (c !== before[i] ? i : -1)).filter((i) => i >= 0)).toEqual([15, 16]); // TDS Amt and CHQ Amt only
    });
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
    await waitFor(() => expect(button(/Save changes/).disabled).toBe(false));
  });

  it("Period takes 0 to 999 and 0 reads 'Same day'", async () => {
    const report = await seedExtension();
    const ref = report.records[0]!.reference_id!;
    await openScreen("Approvals");
    await openReport(report.report_id);
    fireEvent.click(button(/Modify/));
    type(`Period for ${ref}`, "1000");
    expect(screen.getByRole("alert").textContent).toMatch(/0 to 999/);
    expect(button(/Save changes/).disabled).toBe(true);
    type(`Period for ${ref}`, "0");
    expect(rowOf(ref).textContent).toContain("Same day");
    await waitFor(() => expect(button(/Save changes/).disabled).toBe(false));
  });

  it("someone else's edit: Save says edit_conflict, loads the latest version, saves nothing and keeps the draft", async () => {
    const report = await seedExtension();
    const ref = report.records[0]!.reference_id!;
    await openScreen("Approvals");
    await openReport(report.report_id);
    fireEvent.click(button(/Modify/));
    type(`Period for ${ref}`, "7");
    fireEvent.click(button(/Simulate someone else/));
    await waitFor(() => expect(button(/Save changes/).disabled).toBe(false));
    const calls: string[] = [];
    setTransportForTests((input, init) => {
      calls.push(`${init?.method ?? "GET"} ${input}`);
      return mockFetch(input, init);
    });
    fireEvent.click(button(/Save changes/));
    await waitFor(() =>
      expect(screen.getAllByRole("alert").some((a) => /edit_conflict/.test(a.textContent ?? ""))).toBe(true),
    );
    await waitFor(() => expect(calls.some((c) => c === `GET /api/approvals/${report.report_id}`)).toBe(true)); // reloaded
    expect((await getApproval(report.report_id)).records[0]!.extension_period).toBe(3);
    expect((screen.getByLabelText(`Period for ${ref}`) as HTMLInputElement).value).toBe("7");
  });
});

describe("Modify and the decision buttons: who sees what, on which reports", () => {
  async function asRole(role: "bookkeeper" | "viewer") {
    const report = await seedExtension();
    await openScreen("Approvals");
    await openReport(report.report_id);
    expect(screen.queryByRole("button", { name: /Modify/ })).not.toBeNull(); // the owner has it
    await act(async () => {
      fireEvent.change(screen.getByLabelText("Prototype role"), { target: { value: role } });
    });
  }

  it("a viewer sees no write control at all: no Modify, Approve, Reject or Revert", async () => {
    await asRole("viewer");
    for (const name of [/Modify/, /Approve/, /Reject/, /Revert/])
      expect(screen.queryByRole("button", { name })).toBeNull();
  });

  it("a bookkeeper has Modify but no Approve, Reject or Revert", async () => {
    await asRole("bookkeeper");
    expect(screen.queryByRole("button", { name: /Modify/ })).not.toBeNull();
    for (const name of [/Approve/, /Reject/, /Revert/]) expect(screen.queryByRole("button", { name })).toBeNull();
  });

  it("Revert shows on an approved report for the owner only", async () => {
    const approved = (await listApprovals("approved"))[0]!;
    await openScreen("Approvals");
    fireEvent.click(screen.getByRole("tab", { name: "Approved" }));
    await openReport(approved.report_id);
    expect(screen.queryByRole("button", { name: /Revert/ })).not.toBeNull();
    expect(screen.queryByRole("button", { name: /Modify/ })).toBeNull(); // a decided report is not modified
    await act(async () => {
      fireEvent.change(screen.getByLabelText("Prototype role"), { target: { value: "bookkeeper" } });
    });
    expect(screen.queryByRole("button", { name: /Revert/ })).toBeNull();
  });

  it("no Modify on a Paid-off or a Delete report (Q102); the server refuses it too (409 mode_not_modifiable)", async () => {
    const loan = (await listAllLoans()).find((l) => l.status === "Active" && l.row_version === 1)!;
    await request(`/api/loans/${loan.reference_id}/paid-off`, {
      method: "POST",
      body: { paidoff_date: "2026-12-01", interest_rate: "2" },
    });
    const pending = await listApprovals("pending");
    const paidoff = pending.find((r) => r.mode === "Paidoff")!;
    const del = pending.find((r) => r.mode === "Delete")!;
    await openScreen("Approvals");
    await openReport(paidoff.report_id);
    expect(screen.queryByRole("button", { name: /Modify/ })).toBeNull();
    expect(screen.queryByRole("button", { name: /Approve/ })).not.toBeNull(); // still decided by the owner
    fireEvent.click(await screen.findByRole("button", { name: new RegExp(del.report_id) }));
    await screen.findByRole("heading", { name: del.report_id });
    expect(screen.queryByRole("button", { name: /Modify/ })).toBeNull();
    for (const id of [paidoff.report_id, del.report_id]) {
      const detail = await getApproval(id);
      const rows: RowEdit[] = [
        { record_id: detail.records[0]!.id!, extension_period: 1, extension_period_unit: "months", tds_flag: false },
      ];
      expect(await caught(saveModifications(detail, rows))).toMatchObject({ status: 409, code: "mode_not_modifiable" });
    }
  });
});

function edit(report: ReportDetail, index: number, change: Partial<RowEdit> = {}): RowEdit {
  const r = report.records[index]!;
  return {
    record_id: r.id!,
    extension_period: r.extension_period,
    extension_period_unit: r.extension_period_unit,
    tds_flag: r.tds_flag,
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
    expect(after.modified_by_role).toBeNull();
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

  it("refuses a viewer (403) and any row that names Interest % or Comm % (422, Q78)", async () => {
    const report = await seedExtension();
    setPrototypeRole("viewer");
    expect(await caught(saveModifications(report, [edit(report, 0, { extension_period: 2 })]))).toMatchObject({
      status: 403,
    });
    setPrototypeRole("bookkeeper");
    for (const rate of [{ commission_rate: "1" }, { interest_rate: "3" }]) {
      const body = { rows: [{ ...edit(report, 0, { extension_period: 2 }), ...rate }] };
      const error = await caught(
        request(`/api/reports/${report.report_id}/records`, {
          method: "PUT",
          body,
          ifMatch: `"v${report.row_version}"`,
        }),
      );
      expect(error).toMatchObject({ status: 422 });
    }
    expect((await getApproval(report.report_id)).records[0]!.extension_period).toBe(3);
  });

  it("works every figure out again, keeps what a row said before, and relabels mixed units Both", async () => {
    const report = await seedExtension();
    const saved = await saveModifications(report, [
      edit(report, 0, { extension_period: 10, extension_period_unit: "days" }),
      edit(report, 1, { tds_flag: true }),
    ]);
    expect(saved.mode).toBe("Both");
    expect(saved.modified_by_role).toBe("owner");
    const [first, second, third] = saved.records;
    const a = report.records[0]!;
    const expectA = calcRow({
      amount: a.amount,
      interestRate: a.interest_rate,
      commissionRate: a.commission_rate,
      tds: false,
      period: 10,
      unit: "days",
      giving: a.giving_date,
      due: a.due_date,
    });
    expect(first).toMatchObject({
      interest_amount: expectA.interest,
      chq_amount: expectA.cheque,
      post_extension_due_date: expectA.newDue,
      post_extension_giving_date: a.due_date,
      original_period: 3,
      original_unit: "months",
      original_tds: false,
    });
    expect(second!.tds_amount).not.toBe("0.00");
    expect(second!.commission_amount).toBe(report.records[1]!.commission_amount); // TDS never moves the commission (Q77)
    expect(third!.original_period ?? null).toBeNull(); // an untouched row carries no mark
    // a second change keeps the FIRST original
    const again = await saveModifications(saved, [edit(saved, 0, { extension_period: 20 })]);
    expect(again.records[0]).toMatchObject({ extension_period: 20, original_period: 3, original_unit: "months" });
    // all rows back to days or months relabel the report
    const allDays = await saveModifications(again, [
      edit(again, 0, { extension_period_unit: "days" }),
      edit(again, 1, { extension_period_unit: "days" }),
      edit(again, 2, { extension_period_unit: "days" }),
    ]);
    expect(allDays.mode).toBe("Daily");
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
      post_extension_giving_date: report.records[0]!.giving_date,
    });
    await actOnApproval(saved, "approve", { force: true }); // the seed's three-loan report shares a loan with a deletion
    const loansAfter = new Map((await listAllLoans()).map((l) => [l.reference_id, l]));
    expect(loansAfter.get(zero!)).toEqual(loansBefore.get(zero!)); // dates, status, row_version: untouched
    expect(loansAfter.get(other!)!.due_date).not.toBe(loansBefore.get(other!)!.due_date);
  });
});

/** Active loans of a borrower group (bg1..bg13 in the seed), in the grid's order. */
async function groupLoans(group: string) {
  return (await listAllLoans()).filter((l) => l.status !== "Paidoff" && l.borrower_group === group);
}

describe("the Reports tab", () => {
  it("the calculator picks loans by filter, works rows and totals out on the server, and Send for approval makes a pending report of the ticked loans", async () => {
    const loans = (await groupLoans("bg1")).slice(0, 40);
    await openScreen("Reports");
    expect(await screen.findByText(/Choose loans by borrower/)).toBeTruthy(); // nothing is calculated before a filter
    type("Borrower group", "bg1");
    const mine = await groupLoans("bg1");
    await screen.findAllByRole("checkbox", { name: /^Include / });
    await waitFor(() => expect(screen.getAllByRole("checkbox", { name: /^Include / })).toHaveLength(mine.length));
    const expectTotals = (list: typeof mine) => {
      const rows = list.map((l) =>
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
      return totalsOf(
        list.map((l, i) => ({
          amount: l.amount,
          interest: rows[i]!.interest,
          commission: rows[i]!.commission,
          tds: rows[i]!.tds,
          cheque: rows[i]!.cheque,
        })),
      );
    };
    await waitFor(() =>
      expect(screen.getByTestId("totals-row").textContent).toContain(showMoney(expectTotals(mine).interest)),
    );

    // untick one loan: it leaves the table and the totals, and the report
    const dropped = mine[0]!;
    fireEvent.click(screen.getByLabelText(`Include ${dropped.reference_id}`));
    const rest = mine.slice(1);
    await waitFor(() =>
      expect(screen.getByTestId("totals-row").textContent).toContain(showMoney(expectTotals(rest).interest)),
    );
    expect(loans.length).toBeGreaterThan(1);

    fireEvent.click(button(/Send for approval/));
    await screen.findByRole("status");
    const sent = (await listApprovals("pending")).find(
      (r) => r.record_count === rest.length && r.mode === "Monthly" && r.actor === "FORM",
    )!;
    expect(sent).toBeTruthy();
    const ids = (await getApproval(sent.report_id)).records.map((r) => r.reference_id);
    expect(ids).toEqual(rest.map((l) => l.reference_id));
    expect(ids).not.toContain(dropped.reference_id);
    expect(screen.getByRole("status").textContent).toContain(sent.report_id);
    await waitFor(() =>
      expect(within(screen.getByRole("group", { name: "History" })).getByText(sent.report_id)).toBeTruthy(),
    );
  });

  it("period 0 is not allowed when creating a report (Q67): a message, no Send, and the server says 422", async () => {
    await openScreen("Reports");
    type("Borrower group", "bg2");
    type("Period", "0");
    expect(screen.getByRole("alert").textContent).toMatch(/Period must be 1 to 999/);
    expect(button(/Send for approval/).disabled).toBe(true);
    const ref = (await groupLoans("bg2"))[0]!.reference_id;
    const body: CalculatorBody = {
      mode: "Monthly",
      interest_rate: "2",
      commission_rate: "0",
      extension_period: 0,
      extension_period_unit: "months",
      tds_flag: false,
      filters: { borrower_group: "bg2" },
    };
    expect(await caught(calculate(body))).toMatchObject({ status: 422 });
    expect(await caught(sendForApproval({ ...body, records: [{ reference_id: ref }] }))).toMatchObject({ status: 422 });
  });

  it("Both takes a unit per loan, and Commission % is always shown, with or without TDS (Q77)", async () => {
    await openScreen("Reports");
    expect(screen.getByLabelText("Commission %")).toBeTruthy();
    fireEvent.click(screen.getByLabelText("TDS"));
    expect(screen.getByLabelText("Commission %")).toBeTruthy();
    fireEvent.click(screen.getByLabelText("TDS"));
    expect(screen.getByLabelText("Commission %")).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Mode"), { target: { value: "Both" } });
    type("Borrower group", "bg3");
    const mine = await groupLoans("bg3");
    const second = mine[1]!.reference_id;
    await screen.findByLabelText(`Unit for ${second}`);
    fireEvent.change(screen.getByLabelText(`Unit for ${second}`), { target: { value: "days" } });
    await waitFor(() => expect(rowOf(second)?.textContent).toContain("3 days"));
    fireEvent.click(button(/Send for approval/));
    await screen.findByRole("status");
    const sent = (await listApprovals("pending")).find((r) => r.record_count === mine.length && r.mode === "Both")!;
    const units = (await getApproval(sent.report_id)).records.map((r) => r.extension_period_unit);
    expect(units[1]).toBe("days");
    expect(units.filter((u) => u === "months")).toHaveLength(mine.length - 1);
  });

  it("the history lists every report with its mode, status and date, filters by status, and opens one read-only with Print", async () => {
    await openScreen("Reports");
    const history = within(await screen.findByRole("group", { name: "History" }));
    await history.findAllByText(/^RPT_/);
    const everything = (await listReports("all")).items.length;
    expect(history.getAllByRole("listitem")).toHaveLength(everything);
    expect(history.getAllByText("Pending").length).toBeGreaterThan(0);
    fireEvent.click(history.getByRole("tab", { name: "Approved" }));
    const approved = (await listReports("approved")).items[0]!;
    await waitFor(() => expect(history.getAllByRole("listitem")).toHaveLength(1));
    fireEvent.click(await history.findByRole("button", { name: new RegExp(approved.report_id) }));
    expect(await history.findByText("Read-only")).toBeTruthy();
    expect(screen.queryByLabelText(/^Period for /)).toBeNull(); // no inputs: read-only
    await waitFor(() =>
      expect((history.getByRole("button", { name: /Print/ }) as HTMLButtonElement).disabled).toBe(false),
    );
    fireEvent.click(history.getByRole("button", { name: /Print/ }));
    expect(window.location.pathname).toBe(`/reports/${approved.report_id}/print`); // the id, nothing else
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
    fireEvent.click(screen.getByRole("button", { name: "Extend" }));
    expect(onSubmit).toHaveBeenLastCalledWith(expect.objectContaining({ tds_flag: false, commission_rate: "1" }));
    fireEvent.click(screen.getByLabelText("TDS"));
    expect(screen.getByText("Commission %")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Extend" }));
    expect(onSubmit).toHaveBeenLastCalledWith(expect.objectContaining({ tds_flag: true, commission_rate: "1" }));
    fireEvent.change(screen.getByRole("spinbutton", { name: /Commission/ }), { target: { value: "" } });
    expect((screen.getByRole("button", { name: "Extend" }) as HTMLButtonElement).disabled).toBe(true); // a rate is needed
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
  const renderPrint = (id: string) => render(wrap(<ReportPrintPage reportId={id} />));

  it("the route holds the report id and nothing else", () => {
    expect(printIdOf("/reports/RPT_20261206_12/print")).toBe("RPT_20261206_12");
    for (const path of [
      "/",
      "/reports",
      "/reports/RPT_20261206_12",
      "/reports/borrower-name/print",
      "/reports/RPT_1/print",
      "/reports/RPT_20261206_12/print/x",
    ])
      expect(printIdOf(path)).toBeNull();
  });

  it("a pending report prints 'Pending approval: not final', a Same day row with no new interest or commission, and an asterisk with its footnote", async () => {
    const report = await modifiedPending();
    renderPrint(report.report_id);
    const sheet = within(await screen.findByRole("article", { name: "Loan interest report" }));
    expect(sheet.getByText("Pending approval: not final")).toBeTruthy();
    expect(sheet.getByText(report.report_id)).toBeTruthy();
    expect(sheet.getByText("Created", { selector: "dt" })).toBeTruthy();
    expect(sheet.getByText("Last modified", { selector: "dt" }).nextElementSibling!.textContent).toMatch(
      /^owner, \d{2} [A-Z][a-z]{2} \d{4} \d{2}:\d{2}$/,
    );
    expect(sheet.getByText("Approved", { selector: "dt" }).nextElementSibling!.textContent).toBe("Not approved");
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

  it("an approved report has no pending banner and names the role that approved it", async () => {
    const report = await modifiedPending();
    await actOnApproval(report, "approve", { force: true });
    renderPrint(report.report_id);
    const sheet = within(await screen.findByRole("article", { name: "Loan interest report" }));
    expect(sheet.queryByText("Pending approval: not final")).toBeNull();
    expect(sheet.getByText("Approved", { selector: "dt" }).nextElementSibling!.textContent).toMatch(/^owner, /);
  });

  it("Print calls window.print inside try/catch; a blocked frame gets a plain line", async () => {
    const report = await modifiedPending();
    renderPrint(report.report_id);
    await screen.findByRole("article", { name: "Loan interest report" });
    const print = vi.fn();
    window.print = print;
    fireEvent.click(screen.getByRole("button", { name: /Print/ }));
    expect(print).toHaveBeenCalledTimes(1);
    window.print = () => {
      throw new Error("blocked");
    };
    fireEvent.click(screen.getByRole("button", { name: /Print/ }));
    expect(screen.getByRole("status").textContent).toMatch(/blocked/);
  });
});
