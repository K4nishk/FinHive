// @vitest-environment jsdom
// Q211 and the owner's rule of 2026-12-23: a deposits report, from ticked rows to Approvals, Modify and
// the print. The stand-in server answers; the sums are checked against the figures worked by hand.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { toast } from "sonner";
import { App } from "@/App";
import { pick } from "@/test/pick";
import { actOnApproval, getApproval, listApprovals } from "@/api/approvals";
import { setPrototypeRole } from "@/api/client";
import { resetMock, setMockLatency } from "@/api/mockServer";
import { calculate, saveModifications, sendForApproval } from "@/api/reports";
import { listAllSecurities } from "@/api/securities";
import type { ReportDetail, ReportRow } from "@/api/types";
import { RoleProvider } from "@/auth/role";
import { balanceOf, calcRow, depositRow, showRupees, yearlyRate } from "@/lib/money";
import { mathLines } from "./DepositMath";
import { blockingMessage, commissionText, editsOf, startDraft } from "./modifyDraft";
import { ReportPrintPage, ReportSheet } from "./ReportPrintPage";
import { ReportDialog } from "./ReportDialog";
import { DEPOSIT_COLUMNS, REPORT_COLUMNS } from "./reportColumns";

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
  setPrototypeRole("owner");
});

const LABELS = ["Amount", "Depositor", "Due", "Period", "Interest", "TDS", "CHQ", "Commission", "Balance"];
/** The first row of the demo the owner checked: 1,25,000 at 12%, 0.15% a month, 90 days, TDS ticked. */
const DEMO = {
  amount: 125000,
  interestRate: "12",
  commissionRate: "1.8",
  tds: true,
  period: 90,
  unit: "days",
} as const;
const TERMS = {
  list_name: "deposits",
  mode: "Daily",
  interest_rate: "12",
  commission_rate: "1.8",
  extension_period: 90,
  extension_period_unit: "days",
  tds_flag: true,
} as const;

const renderApp = () =>
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <RoleProvider>
        <App />
      </RoleProvider>
    </QueryClientProvider>,
  );
const type = (label: string, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
const button = (name: string | RegExp) => screen.getByRole("button", { name }) as HTMLButtonElement;
const deposits = () => listAllSecurities(undefined, "/api/deposits");

async function depositsReport(): Promise<ReportDetail> {
  const ids = (await deposits()).slice(0, 2).map((d) => d.reference_id);
  const { report_id } = await sendForApproval({ ...TERMS, records: ids.map((reference_id) => ({ reference_id })) });
  return getApproval(report_id);
}

describe("the deposits sums", () => {
  it("gives the figures the owner checked, each a whole rupee", () => {
    const out = depositRow(DEMO);
    expect([out.interest, out.tds, out.cheque, out.commission, out.balance]).toEqual([
      "3699.00",
      "370.00",
      "3329.00",
      "555.00",
      "3144.00",
    ]);
    expect([out.newGiving, out.newDue]).toEqual([null, null]);
  });

  it("counts months over 12, gives nothing for a same-day row, and leaves the securities sums alone", () => {
    expect(depositRow({ ...DEMO, period: 3, unit: "months" }).interest).toBe("3750.00");
    expect(depositRow({ ...DEMO, period: 0 }).balance).toBe("0.00");
    expect(calcRow({ ...DEMO, giving: null, due: null }).interest).toBe("3750.00"); // days over 360, as before
  });

  it("shows a balance below zero when the commission is the larger", () => {
    expect(balanceOf("100.00", "250.00")).toBe("-150.00");
    expect(showRupees("-150.00")).toBe("-150");
  });

  it("turns a monthly commission into the yearly one, up to 100% a year", () => {
    expect(yearlyRate("0.15")).toBe("1.8");
    expect(yearlyRate("8.33")).toBe("99.96");
    expect(yearlyRate("8.34")).toBeNull();
    expect(yearlyRate("0.155")).toBeNull();
  });
});

describe("the calculator for deposits", () => {
  it("reports on the deposits shown, on the Deposits tab itself, and sends the report to Approvals", async () => {
    renderApp();
    fireEvent.click(screen.getByTitle("Deposits"));
    const all = await deposits();
    fireEvent.click(await screen.findByRole("button", { name: `Report on all ${all.length} shown` }));
    const dialog = await screen.findByRole("dialog", { name: `Report on ${all.length} deposits` });
    expect(dialog.textContent).toContain(all[0]!.reference_id);
    expect(screen.queryByLabelText("Close Reports")).toBeNull(); // the Reports tab did not open
    expect(within(dialog).queryByLabelText("Borrower")).toBeNull(); // the choice is made: nothing to filter again
    expect(within(dialog).queryByRole("group", { name: "Report on" })).toBeNull();
    type("Annual Interest Rate (%)", "12");
    type("Commission Rate (%)", "0.15");
    expect(screen.getByText("= 1.8% a year")).toBeTruthy();
    fireEvent.click(screen.getByLabelText("TDS"));

    const table = await screen.findByRole("region", { name: "Calculated rows" });
    expect(
      within(table)
        .getAllByRole("columnheader")
        .slice(0, 9)
        .map((h) => h.textContent),
    ).toEqual(LABELS);
    const first = all[0]!;
    const out = depositRow({ ...DEMO, amount: first.amount });
    await waitFor(() => {
      const cells = [...table.querySelectorAll(`tr[data-record="${first.reference_id}"] td`)].map((c) => c.textContent);
      expect(cells.slice(4)).toEqual([out.interest, out.tds, out.cheque, out.commission, out.balance].map(showRupees));
    });

    fireEvent.click(button(/Send for approval/));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(screen.getByText(`Showing ${all.length} of ${all.length} deposits`, { exact: false })).toBeTruthy();
    const made = (await listApprovals("pending")).find((r) => r.list_name === "deposits")!;
    expect(made.record_count).toBe(all.length);
    const rows = (await getApproval(made.report_id)).records;
    expect(new Set(rows.map((r) => r.commission_rate))).toEqual(new Set(["1.8"]));
  });

  it("changes lists without carrying the commission or the rows over", async () => {
    renderApp();
    fireEvent.click(await screen.findByTitle("Reports"));
    await screen.findByLabelText("Annual Commission Rate (%)");
    type("Annual Commission Rate (%)", "2");
    const lists = screen.getByRole("group", { name: "Report on" });
    fireEvent.click(within(lists).getByRole("button", { name: "Deposits" }));
    expect((screen.getByLabelText("Commission Rate (%)") as HTMLInputElement).value).toBe("");
    expect((screen.getByLabelText("Mode") as HTMLButtonElement).value).toBe("Daily");
    expect(screen.getByLabelText("Borrower")).toBeTruthy(); // the filters
  });

  it("reports on securities in the same window, over the Securities tab", async () => {
    renderApp();
    await screen.findByText("Showing 600 of 600 securities", {}, { timeout: 5000 });
    fireEvent.click(button("Report on all 600 shown"));
    const active = (await listAllSecurities()).filter((l) => l.status !== "Paidoff").length;
    const dialog = await screen.findByRole("dialog", { name: `Report on ${active} securities` });
    expect(dialog.textContent).toContain("Approval moves the due dates.");
    expect(screen.queryByLabelText("Close Reports")).toBeNull();
    type("Annual Interest Rate (%)", "2");
    type("Annual Commission Rate (%)", "1");
    await waitFor(() => expect(button(/Send for approval/).disabled).toBe(false));
    fireEvent.click(button(/Send for approval/));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    const made = (await listApprovals("pending")).find((r) => r.record_count === active);
    expect(made).toMatchObject({ list_name: "securities", mode: "Monthly" });
  }, 20000);

  it("answers for the ids asked and nothing else", async () => {
    const [a, b] = await deposits();
    const answer = await calculate({ ...TERMS, reference_ids: [b!.reference_id] });
    expect(answer.lines.map((l) => l.reference_id)).toEqual([b!.reference_id]);
    expect(answer.lines[0]!.post_extension_due_date).toBeNull();
    expect(a!.reference_id).not.toBe(b!.reference_id);
  });
});

describe("Mode, Unit and Period stay in step", () => {
  const value = (label: string) => (screen.getByLabelText(label) as HTMLButtonElement).value;
  const terms = () => [value("Mode"), value("Period"), value("Unit")];

  async function openWithOneDeposit() {
    const [one] = await deposits();
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <RoleProvider>
          <ReportDialog
            picked={{ list: "deposits", ids: [one!.reference_id] }}
            onClose={() => undefined}
            onSent={() => undefined}
          />
        </RoleProvider>
      </QueryClientProvider>,
    );
    type("Annual Interest Rate (%)", "12");
    type("Commission Rate (%)", "0.15");
    const row = `tr[data-record="${one!.reference_id}"] td:nth-child(4)`;
    return {
      ref: one!.reference_id,
      shows: (p: string) => waitFor(() => expect(document.querySelector(row)?.textContent).toBe(p)),
    };
  }

  it("choosing Both keeps 90 days, and never makes it 90 months", async () => {
    const { shows } = await openWithOneDeposit();
    expect(terms()).toEqual(["Daily", "90", "days"]);
    await shows("90D");
    pick("Mode", "Both");
    expect(terms()).toEqual(["Both", "90", "days"]);
    await shows("90D");
  });

  it("the Unit can be chosen in any mode, and the mode and the starting period follow it", async () => {
    const { shows } = await openWithOneDeposit();
    pick("Unit", "months");
    expect(terms()).toEqual(["Monthly", "3", "months"]);
    await shows("3M");
    type("Period", "6"); // the person's own period is kept
    pick("Mode", "Daily");
    expect(terms()).toEqual(["Daily", "6", "days"]);
    await shows("6D");
  });

  it("in Both, the Unit above sets every row, and a row can still differ after it", async () => {
    const { ref, shows } = await openWithOneDeposit();
    pick("Mode", "Both");
    const own = `Unit for ${ref}`;
    await screen.findByLabelText(own);
    pick(own, "months");
    await shows("90M");
    pick("Unit", "months");
    pick("Unit", "days");
    expect(value(own)).toBe("days");
    await shows("90D");
  });
});

describe("a deposits report in Approvals", () => {
  it("says no due date moves, and approving it changes no deposit", async () => {
    const report = await depositsReport();
    const before = await deposits();
    renderApp();
    fireEvent.click(screen.getByTitle("Approvals"));
    fireEvent.click(await screen.findByRole("button", { name: new RegExp(report.report_id) }));
    await screen.findByRole("heading", { name: report.report_id });
    expect(screen.getAllByText(/Deposits interest \(daily\)/).length).toBeGreaterThan(0);
    fireEvent.click(button("Approve"));
    const dialog = await screen.findByRole("alertdialog");
    expect(dialog.textContent).toContain("no due date moves");
    fireEvent.click(within(dialog).getByRole("button", { name: "Approve" }));
    await waitFor(async () => expect((await getApproval(report.report_id)).status).toBe("approved"));
    expect(await deposits()).toEqual(before);
    const approved = await getApproval(report.report_id);
    await actOnApproval(approved, "revert", { force: false });
    expect(await deposits()).toEqual(before);
  });

  it("lets Modify change the commission on its own, with the server's figure shown before Save", async () => {
    const report = await depositsReport();
    const [first] = report.records;
    renderApp();
    fireEvent.click(screen.getByTitle("Approvals"));
    fireEvent.click(await screen.findByRole("button", { name: new RegExp(report.report_id) }));
    fireEvent.click(await screen.findByRole("button", { name: /Modify/ }));
    type(`Annual Commission Rate (%) for ${first!.reference_id}`, "2.4");
    const want = depositRow({ ...DEMO, amount: first!.amount, commissionRate: "2.4" });
    const row = () => document.querySelector(`tr[data-record="${first!.reference_id}"]`)!;
    await waitFor(() => expect(row().lastElementChild!.textContent).toBe(showRupees(want.balance)));
    fireEvent.click(button("Save changes"));
    await waitFor(async () => {
      const saved = (await getApproval(report.report_id)).records.find((r) => r.id === first!.id)!;
      expect([saved.interest_rate, saved.commission_rate]).toEqual(["12.00", "2.40"]);
      expect(saved.balance_amount).toBe(want.balance);
    });
    expect(row().textContent).not.toContain("NaN");
  });

  it("does not hold a deposit's rates to the total a security's row has", async () => {
    const { records } = await depositsReport();
    const draft = startDraft(records, "deposits");
    const id = records[0]!.id!;
    draft[id] = { ...draft[id]!, interest: "20" }; // above 12 + 1.8
    expect(blockingMessage(records, draft)).toBeNull();
    expect(commissionText(records[0]!, draft[id]!)).toBe("1.8");
    expect(editsOf(records, draft)).toMatchObject([{ interest_rate: "20", commission_rate: "1.8" }]);
    draft[id] = { ...draft[id]!, commission: "101" };
    expect(blockingMessage(records, draft)).toMatch(/commission rate must be/);
  });

  it("is not counted as a security awaiting approval", async () => {
    renderApp();
    const count = async () => (await screen.findByText(/awaiting approval$/)).textContent;
    const before = await count();
    cleanup();
    await depositsReport();
    renderApp();
    expect(await count()).toBe(before);
  });

  it("saves nothing when one row of the batch is refused", async () => {
    const report = await depositsReport();
    const [a, b] = report.records;
    const edit = (r: ReportRow, rate: string) => ({
      record_id: r.id!,
      extension_period: 30,
      extension_period_unit: "days" as const,
      tds_flag: true,
      interest_rate: rate,
      commission_rate: "1",
    });
    await expect(saveModifications(report, [edit(a!, "10"), edit(b!, "150")])).rejects.toMatchObject({ status: 422 });
    expect((await getApproval(report.report_id)).records).toEqual(report.records);
  });
});

describe("the math and the paper", () => {
  it("writes every sum of a row out", async () => {
    const { records } = await depositsReport();
    const out = depositRow(DEMO);
    const row = {
      ...records[0]!,
      amount: DEMO.amount,
      interest_amount: out.interest,
      commission_amount: out.commission,
      tds_amount: out.tds,
      chq_amount: out.cheque,
      balance_amount: out.balance!,
    };
    expect(mathLines(row)).toEqual([
      "Interest: 1,25,000 x 12/100 x 90/365 = 3,699",
      "TDS: 10% of 3,699 = 370",
      "CHQ: 3,699 - 370 = 3,329",
      "Commission: 1,25,000 x 1.8/100 x 90/365 = 555",
      "Balance: 3,699 - 555 = 3,144",
    ]);
    expect(mathLines({ ...row, tds_flag: false })[1]).toBe("TDS: not ticked, so 0");
    expect(mathLines({ ...row, interest_amount: null })).toEqual([]);
  });

  it("prints the same columns, with both rates at the top and a Balance total", async () => {
    const report = await depositsReport();
    const { container } = render(<ReportSheet report={report} />);
    expect(screen.getByRole("heading", { level: 1 }).textContent).toBe(`Deposits Interest Report ${report.report_id}`);
    expect(screen.getByTestId("report-rate").textContent).toBe(
      "Annual Interest rate = 12% · Annual Commission rate = 1.8%",
    );
    expect([...container.querySelector("thead tr")!.children].map((h) => h.textContent)).toEqual(LABELS);
    const sum = report.records.reduce((n, r) => n + Number(r.balance_amount), 0);
    expect(screen.getByTestId("totals-row").lastElementChild!.textContent).toBe(showRupees(sum));
  });

  const openPrint = (id: string) =>
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <ReportPrintPage reportId={id} />
      </QueryClientProvider>,
    );
  const labels = () => [...document.querySelector(".print-sheet thead tr")!.children].map((h) => h.textContent);

  it("asks With or Without Balance before it shows the paper, and leaves the column and its totals out", async () => {
    const report = await depositsReport();
    openPrint(report.report_id);
    const dialog = await screen.findByRole("dialog", { name: "Print the Balance column?" });
    expect(document.querySelector(".print-sheet")).toBeNull(); // nothing to print before the answer
    fireEvent.click(within(dialog).getByRole("button", { name: "Without Balance" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(labels()).toEqual(LABELS.slice(0, -1));
    expect(document.querySelector(".print-sheet")!.textContent).not.toContain("Balance");
    const commission = report.records.reduce((n, r) => n + Number(r.commission_amount), 0);
    for (const id of ["totals-row", "subtotal-row"])
      expect(
        [...screen.getAllByTestId(id)[0]!.children].reduce((n, c) => n + (c as HTMLTableCellElement).colSpan, 0),
      ).toBe(8);
    expect(screen.getByTestId("totals-row").lastElementChild!.textContent).toBe(showRupees(commission));

    fireEvent.click(button("With Balance")); // changed on the page itself
    expect(labels()).toEqual(LABELS);
    expect(button("With Balance").getAttribute("aria-pressed")).toBe("true");
  });

  it("asks nothing for a securities report", async () => {
    const [one] = (await listAllSecurities()).filter((s) => s.status !== "Paidoff");
    const { report_id } = await sendForApproval({
      ...TERMS,
      list_name: "securities",
      records: [{ reference_id: one!.reference_id }],
    });
    openPrint(report_id);
    await waitFor(() => expect(document.querySelector(".print-sheet")).not.toBeNull());
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.queryByRole("group", { name: "Balance column" })).toBeNull();
  });

  it("fits the paper a securities report fits: its fixed columns are no wider", () => {
    const ch = (columns: typeof REPORT_COLUMNS) =>
      columns.reduce((n, c) => n + Number(/^calc\(([\d.]+)ch/.exec(c.width)?.[1] ?? 0), 0);
    expect(DEPOSIT_COLUMNS.length).toBe(REPORT_COLUMNS.length);
    expect(ch(DEPOSIT_COLUMNS)).toBeLessThanOrEqual(ch(REPORT_COLUMNS));
  });
});

it("an approval refreshes the Deposits list too, and claims no conflict when there was none", async () => {
  const { report_id } = await depositsReport();
  const refresh = vi.spyOn(QueryClient.prototype, "invalidateQueries");
  const said = vi.spyOn(toast, "success");
  renderApp();
  fireEvent.click(await screen.findByTitle("Approvals"));
  fireEvent.click(await screen.findByRole("button", { name: new RegExp(report_id) }));
  fireEvent.click(await screen.findByRole("button", { name: "Approve" }));
  fireEvent.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "Approve" }));
  await waitFor(() => expect(said).toHaveBeenCalledWith(`${report_id} approved.`));
  await waitFor(() => expect(refresh.mock.calls.map(([f]) => f?.queryKey)).toContainEqual(["deposits"]));
  refresh.mockRestore();
  said.mockRestore();
});
