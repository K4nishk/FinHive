// @vitest-environment jsdom
// The owner never approves what he cannot see: a deposit extension's new due date on its page, in Modify
// and on paper; and the dates and values a Create, Update or Import replace report would write.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeAll, beforeEach, describe, expect, it } from "vitest";
import { App } from "@/App";
import { getApproval } from "@/api/approvals";
import { setPrototypeRole } from "@/api/client";
import { resetMock, setMockLatency } from "@/api/mockServer";
import { sendForApproval } from "@/api/reports";
import { extendSecurities, listAllSecurities } from "@/api/securities";
import type { ReportDetail, ReportList, ReportMode, ReportRow } from "@/api/types";
import { RoleProvider } from "@/auth/role";
import { ReportSheet } from "@/features/reports/ReportPrintPage";
import { addToDate } from "@/lib/dates";
import { formatDate, formatInr } from "@/lib/utils";
import { ChangeTable } from "./ChangeTable";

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

const client = () => new QueryClient({ defaultOptions: { queries: { retry: false } } });
const deposits = () => listAllSecurities(undefined, "/api/deposits");
const heads = () => [...document.querySelectorAll("thead th")].map((th) => th.textContent);
const shown = () => document.body.textContent!;

async function extension() {
  const [deposit] = await deposits();
  const terms = { extension_period: 3, interest_rate: "12", commission_rate: "0", tds_flag: false } as const;
  const out = await extendSecurities([deposit!], { ...terms, extension_period_unit: "months" }, "/api/deposits");
  return getApproval((out as { reportId: string }).reportId);
}

async function interestOnly() {
  const [deposit] = await deposits();
  const { report_id } = await sendForApproval({
    list_name: "deposits",
    mode: "Monthly",
    interest_rate: "12",
    commission_rate: "0",
    extension_period: 3,
    extension_period_unit: "months",
    tds_flag: false,
    records: [{ reference_id: deposit!.reference_id }],
  });
  return getApproval(report_id);
}

async function open(report: ReportDetail) {
  render(
    <QueryClientProvider client={client()}>
      <RoleProvider>
        <App />
      </RoleProvider>
    </QueryClientProvider>,
  );
  fireEvent.click(screen.getByTitle("Approvals"));
  fireEvent.click(await screen.findByRole("button", { name: new RegExp(report.report_id) }));
  await screen.findByRole("heading", { name: report.report_id });
}

describe("a deposits report that moves due dates", () => {
  it("shows the new due date on its page, and works it out again while Modify is open", async () => {
    const report = await extension();
    const [row] = report.records;
    await open(report);
    expect(heads()).toContain("New due date");
    expect(shown()).toContain(formatDate(row!.post_extension_due_date));

    fireEvent.click(screen.getByRole("button", { name: "Modify" }));
    expect(heads()).toContain("New due date");
    const period = screen.getByLabelText(`Period for ${row!.reference_id}`);
    fireEvent.change(period, { target: { value: "5" } });
    await waitFor(() => expect(shown()).toContain(formatDate(addToDate(row!.due_date!, 5, "months"))));
    fireEvent.change(period, { target: { value: "0" } });
    await waitFor(() => expect(shown()).not.toContain(formatDate(addToDate(row!.due_date!, 5, "months"))));
    const cells = [...document.querySelector(`tr[data-record="${row!.reference_id}"]`)!.children];
    expect(cells.filter((c) => c.textContent === formatDate(row!.due_date))).toHaveLength(2); // old and new
  });

  it("prints it too", async () => {
    const report = await extension();
    render(<ReportSheet report={report} />);
    expect(heads()).toContain("New due date");
    expect(shown()).toContain(formatDate(report.records[0]!.post_extension_due_date));
    const cells = document.querySelector("[data-testid=totals-row]")!.querySelectorAll("td");
    const width = [...cells].reduce((n, td) => n + td.colSpan, 0);
    expect(width).toBe(heads().length); // the total row still lines up
  });

  it("is not a column of a plain interest report, on screen or on paper", async () => {
    const report = await interestOnly();
    await open(report);
    expect(heads()).not.toContain("New due date");
    cleanup();
    render(<ReportSheet report={report} />);
    expect(heads()).not.toContain("New due date");
  });
});

const row = (over: Partial<ReportRow>) =>
  ({
    id: 1,
    reference_id: null,
    borrower_name: "made up borrower",
    borrower_group: "north",
    depositor_name: "made up depositor",
    depositor_group: "south",
    amount: 222222,
    giving_date: null,
    due_date: null,
    due_period: null,
    post_extension_giving_date: null,
    post_extension_due_date: null,
    ...over,
  }) as ReportRow;

function table(mode: ReportMode, list: ReportList, record: ReportRow, status = "pending") {
  const report = { mode, list_name: list, status, records: [record] } as unknown as ReportDetail;
  render(
    <QueryClientProvider client={client()}>
      <ChangeTable report={report} />
    </QueryClientProvider>,
  );
}

describe.each<[ReportList, "/api/securities" | "/api/deposits"]>([
  ["securities", "/api/securities"],
  ["deposits", "/api/deposits"],
])("the change rows of %s", (list, base) => {
  const current = async () => (await listAllSecurities(undefined, base)).find((r) => r.due_date)!;

  it("shows what a Create report would write, its giving and due date included", () => {
    table("Create", list, row({ post_extension_giving_date: "2026-05-01", post_extension_due_date: "2026-09-01" }));
    for (const words of [
      "Borrower group: north",
      "Depositor: MADE UP DEPOSITOR",
      "Depositor group: south",
      `Giving date: ${formatDate("2026-05-01")}`,
      `Due date: ${formatDate("2026-09-01")}`,
    ])
      expect(screen.getByText(words)).toBeTruthy();
  });

  it("works a Create report's due date out from its period, as approval does", () => {
    table("Create", list, row({ post_extension_giving_date: "2026-05-01", due_period: 3 }));
    expect(screen.getByText(`Due date: ${formatDate("2026-08-01")}`)).toBeTruthy();
  });

  it("shows old and new for what an Update report changes", async () => {
    const now = await current();
    const record = row({ ...now, id: 1, amount: now.amount + 5, depositor_name: "someone new" } as never);
    table("Update", list, record);
    expect(await screen.findByText(`Amount: ${formatInr(now.amount)} → ${formatInr(now.amount + 5)}`)).toBeTruthy();
    expect(screen.getByText(`Depositor: ${now.depositor_name.toUpperCase()} → SOMEONE NEW`)).toBeTruthy();
    expect(screen.getByText(`Borrower: ${now.borrower_name.toUpperCase()}`)).toBeTruthy();
  });

  it("shows only what an Update writes: not a date or a group that was changed by hand since", async () => {
    const now = await current();
    table("Update", list, row({ ...now, id: 1, due_date: "2020-01-01", borrower_group: "old group" } as never));
    expect(await screen.findByText(`Borrower: ${now.borrower_name.toUpperCase()}`)).toBeTruthy();
    expect(shown()).not.toMatch(/→|Due date:|Giving date:|group:/);
  });

  it("shows old and new dates for an import replacement, a removed due date too", async () => {
    const now = await current();
    table("Replace", list, row({ ...now, id: 1, giving_date: "2026-05-02", due_date: null } as never));
    expect(await screen.findByText(`Due date: ${formatDate(now.due_date)} → none`)).toBeTruthy();
    expect(screen.getByText(`Giving date: ${formatDate(now.giving_date)} → ${formatDate("2026-05-02")}`)).toBeTruthy();
  });

  it("shows only the report's values once it is decided: the ledger is no longer 'before'", async () => {
    const now = await current();
    table("Update", list, row({ ...now, id: 1, amount: now.amount + 5 } as never), "approved");
    expect(screen.getByText(`Amount: ${formatInr(now.amount + 5)}`)).toBeTruthy();
    expect(shown()).not.toContain("→");
  });
});
