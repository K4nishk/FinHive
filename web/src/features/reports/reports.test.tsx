// @vitest-environment jsdom
// Modify, the Reports tab, the Extend dialog and the print view, against the stand-in server (which
// answers as the real API's snapshot does: filters for the calculator, `records` for a report,
// `modified_by_role`, `original_*`).
import { readFileSync } from "node:fs";
import { join } from "node:path";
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
import { addToDate } from "@/lib/dates";
import { calcRow, formatRate, parseRate, showMoney, totalsOf } from "@/lib/money";
import { formatDate } from "@/lib/utils";
import { ReportPrintPage } from "./ReportPrintPage";
import { rateWasOf } from "./ReportTable";
import { totalsOfRows } from "./sections";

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

/** The banner, with the expiry date the server (and now the stand-in) adds after it. */
const PENDING_BANNER = /^Pending approval: not final(, expires \d{1,2}\/\d{1,2}\/\d{4})?$/;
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
    expect(rowOf(a!.reference_id!).textContent).toContain("3M → 10D");
    expect(rowOf(b!.reference_id!).textContent).toContain("3M → Same day");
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

  it("ticking TDS changes only that row's TDS Amount and CHQ Amount (the commission is not touched, Q77)", async () => {
    const report = await seedExtension();
    const rec = report.records[0]!;
    const ref = rec.reference_id!;
    await openScreen("Approvals");
    await openReport(report.report_id);
    fireEvent.click(button(/Modify/));
    const cells = () => [...rowOf(ref).querySelectorAll("td")].map((c) => c.textContent);
    const before = cells();
    fireEvent.click(screen.getByLabelText(`TDS for ${ref}`));
    await waitFor(() => {
      const now = cells();
      // Depositor, Amount, New Giving, New Due, Period, Interest %, Commission %, TDS (a tick: no text), Interest, Commission, CHQ, TDS Amount
      expect(now.map((c, i) => (c !== before[i] ? i : -1)).filter((i) => i >= 0)).toEqual([10, 11]); // CHQ Amount and TDS Amount only
    });
    expect(button(/Save changes/).disabled).toBe(false); // nothing about commission blocks the save
  });

  describe("the row's Annual Interest Rate (Q113)", () => {
    const interestBox = (ref: string) =>
      screen.getByLabelText(`Annual Interest Rate (%) for ${ref}`) as HTMLInputElement;
    const commissionOf = (ref: string) => screen.getByLabelText(`Annual Commission Rate (%) for ${ref}`).textContent;

    it("the rate inputs exist only while Modify is open", async () => {
      const report = await seedExtension();
      const ref = report.records[0]!.reference_id!;
      await openScreen("Approvals");
      await openReport(report.report_id);
      expect(screen.queryByLabelText(`Annual Interest Rate (%) for ${ref}`)).toBeNull();
      expect(screen.queryByText("Annual Interest Rate (%)")).toBeNull(); // not even a header
      fireEvent.click(button(/Modify/));
      expect(interestBox(ref).value).toBe(String(Number(report.records[0]!.interest_rate)));
      expect(screen.getByText("Annual Interest Rate (%)")).toBeTruthy();
      fireEvent.click(button("Cancel"));
      expect(screen.queryByLabelText(`Annual Interest Rate (%) for ${ref}`)).toBeNull();
    });

    it("the commission shows total less interest, read-only, and updates as you type", async () => {
      const report = await seedExtension();
      const rec = report.records[0]!;
      const ref = rec.reference_id!;
      const total = Number(rec.interest_rate) + Number(rec.commission_rate);
      await openScreen("Approvals");
      await openReport(report.report_id);
      fireEvent.click(button(/Modify/));
      expect(screen.queryByLabelText(`Annual Commission Rate (%) for ${ref}`)!.tagName).toBe("TD"); // text, not an input
      expect(commissionOf(ref)).toBe(String(Number(rec.commission_rate)));
      type(`Annual Interest Rate (%) for ${ref}`, "0.5");
      expect(commissionOf(ref)).toBe(String(total - 0.5));
      type(`Annual Interest Rate (%) for ${ref}`, String(total));
      expect(commissionOf(ref)).toBe("0");
      type(`Annual Interest Rate (%) for ${ref}`, String(total + 1)); // above the total: no commission to show
      expect(commissionOf(ref)).toBe("-");
    });

    it("recalculates that row from the server's calculator, and Save sends the new rate in the same PUT; the other rows are left alone", async () => {
      const report = await seedExtension();
      const [a, b] = report.records;
      const ref = a!.reference_id!;
      const total = Number(a!.interest_rate) + Number(a!.commission_rate);
      const newInterest = Math.round((total / 3) * 100) / 100;
      await openScreen("Approvals");
      await openReport(report.report_id);
      const sent: { method: string; url: string; body: unknown }[] = [];
      setTransportForTests((input, init) => {
        sent.push({
          method: init?.method ?? "GET",
          url: String(input),
          body: init?.body ? JSON.parse(String(init.body)) : null,
        });
        return mockFetch(input, init);
      });
      fireEvent.click(button(/Modify/));
      type(`Annual Interest Rate (%) for ${ref}`, String(newInterest));
      const expected = calcRow({
        amount: a!.amount,
        interestRate: String(newInterest),
        commissionRate: String(Math.round((total - newInterest) * 100) / 100),
        tds: false,
        period: 3,
        unit: "months",
        giving: a!.giving_date,
        due: a!.due_date,
      });
      await waitFor(() => expect(rowOf(ref).textContent).toContain(showMoney(expected.interest)));
      expect(rowOf(ref).textContent).toContain(showMoney(expected.commission));
      const calc = sent.filter((s) => s.method === "POST" && s.url.startsWith("/api/calculations")).at(-1)!;
      expect(calc.body).toMatchObject({ interest_rate: String(newInterest) });
      expect(sent.some((s) => s.method === "PUT")).toBe(false); // a draft only
      await waitFor(() => expect(button(/Save changes/).disabled).toBe(false));
      fireEvent.click(button(/Save changes/));
      await screen.findByTestId("modified-by");
      const puts = sent.filter((s) => s.method === "PUT");
      expect(puts).toHaveLength(1);
      expect(puts[0]!.body).toEqual({
        rows: [
          {
            record_id: a!.id,
            extension_period: 3,
            extension_period_unit: "months",
            tds_flag: false,
            interest_rate: String(newInterest), // no commission rate: the server sets it
          },
        ],
      });
      const saved = await getApproval(report.report_id);
      expect(Number(saved.records[0]!.interest_rate)).toBe(newInterest);
      expect(Number(saved.records[0]!.interest_rate) + Number(saved.records[0]!.commission_rate)).toBeCloseTo(total, 4);
      expect(saved.records[0]!.interest_amount).toBe(expected.interest);
      expect(saved.records[1]).toMatchObject({ interest_rate: b!.interest_rate, interest_amount: b!.interest_amount });
      expect(saved.modified_by_role).toBe("owner");
    });

    it("an interest rate above the total, or one that is not a number, blocks Save with the reason", async () => {
      const report = await seedExtension();
      const rec = report.records[0]!;
      const ref = rec.reference_id!;
      const total = Number(rec.interest_rate) + Number(rec.commission_rate);
      await openScreen("Approvals");
      await openReport(report.report_id);
      fireEvent.click(button(/Modify/));
      for (const bad of [String(total + 0.5), "-1", "1.234", ""]) {
        type(`Annual Interest Rate (%) for ${ref}`, bad);
        expect(screen.getByRole("alert").textContent).toMatch(/Annual Interest Rate must be a number from 0 to /);
        expect(button(/Save changes/).disabled).toBe(true);
      }
      type(`Annual Interest Rate (%) for ${ref}`, String(total / 2)); // inside the range and different from the row's own
      expect(screen.queryByRole("alert")).toBeNull();
      await waitFor(() => expect(button(/Save changes/).disabled).toBe(false));
    });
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

  it("refuses a viewer (403)", async () => {
    const report = await seedExtension();
    setPrototypeRole("viewer");
    expect(await caught(saveModifications(report, [edit(report, 0, { extension_period: 2 })]))).toMatchObject({
      status: 403,
    });
    expect((await getApproval(report.report_id)).records[0]!.extension_period).toBe(3);
  });

  it("takes a row's interest rate (Q113): the commission becomes the total less it, the other row is untouched, and the report counts as modified", async () => {
    const report = await seedExtension();
    const a = report.records[0]!;
    const total = Number(a.interest_rate) + Number(a.commission_rate);
    const saved = await saveModifications(report, [edit(report, 0, { interest_rate: "0.5" })]);
    expect(Number(saved.records[0]!.interest_rate)).toBe(0.5);
    expect(Number(saved.records[0]!.commission_rate)).toBeCloseTo(total - 0.5, 4);
    expect(saved.records[1]).toMatchObject({ interest_rate: report.records[1]!.interest_rate });
    expect(saved.modified_by_role).toBe("owner");
    expect(saved.row_version).toBe(report.row_version + 1);
    expect(saved.records[0]!.original_period ?? null).toBeNull(); // no period original for a rate-only change
  });

  it("keeps the rate pair each row was made with as its original, through every later rate change (Q131)", async () => {
    const report = await seedExtension();
    const a = report.records[0]!;
    const made = [a.interest_rate, a.commission_rate];
    expect([a.original_interest_rate, a.original_commission_rate]).toEqual(made);
    const once = await saveModifications(report, [edit(report, 0, { interest_rate: "0.5" })]);
    const twice = await saveModifications(once, [edit(once, 0, { interest_rate: "0.75" })]);
    expect([twice.records[0]!.original_interest_rate, twice.records[0]!.original_commission_rate]).toEqual(made);
    expect(twice.records[0]!.interest_rate).toBe("0.75");
  });

  it("refuses an interest rate above the total (422 rate_out_of_range), a commission that is not total less interest (422 rate_split_mismatch) or alone (422), and saves nothing", async () => {
    const report = await seedExtension();
    const a = report.records[0]!;
    const total = Number(a.interest_rate) + Number(a.commission_rate);
    const refused = async (rows: Record<string, unknown>[]) =>
      caught(
        request(`/api/reports/${report.report_id}/records`, {
          method: "PUT",
          body: { rows },
          ifMatch: `"v${report.row_version}"`,
        }),
      );
    expect(await refused([{ ...edit(report, 0), interest_rate: String(total + 1) }])).toMatchObject({
      status: 422,
      code: "rate_out_of_range",
    });
    expect(await refused([{ ...edit(report, 0), interest_rate: "0.5", commission_rate: "99" }])).toMatchObject({
      status: 422,
      code: "rate_split_mismatch",
    });
    expect(await refused([{ ...edit(report, 0), commission_rate: "1" }])).toMatchObject({ status: 422 });
    expect(
      await refused([
        { ...edit(report, 1, { extension_period: 5 }) },
        { ...edit(report, 0), interest_rate: String(total + 1) },
      ]),
    ).toMatchObject({ status: 422 });
    const after = await getApproval(report.report_id);
    expect(after.records.map((r) => [r.interest_rate, r.extension_period])).toEqual(
      report.records.map((r) => [r.interest_rate, r.extension_period]),
    );
    expect(after.row_version).toBe(report.row_version);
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
    type("Annual Interest Rate (%)", "2");
    type("Annual Commission Rate (%)", "0");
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
    type("Annual Interest Rate (%)", "2");
    type("Annual Commission Rate (%)", "0");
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
    expect(screen.getByLabelText("Annual Commission Rate (%)")).toBeTruthy();
    fireEvent.click(screen.getByLabelText("TDS"));
    expect(screen.getByLabelText("Annual Commission Rate (%)")).toBeTruthy();
    fireEvent.click(screen.getByLabelText("TDS"));
    expect(screen.getByLabelText("Annual Commission Rate (%)")).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Mode"), { target: { value: "Both" } });
    type("Annual Interest Rate (%)", "2");
    type("Annual Commission Rate (%)", "0");
    type("Borrower group", "bg3");
    const mine = await groupLoans("bg3");
    const second = mine[1]!.reference_id;
    await screen.findByLabelText(`Unit for ${second}`);
    fireEvent.change(screen.getByLabelText(`Unit for ${second}`), { target: { value: "days" } });
    await waitFor(() => expect(rowOf(second)?.textContent).toContain("3D"));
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

  it("has Annual Interest Rate (%), Annual Commission Rate (%), Period, Unit and TDS; the commission is always shown and sent, TDS or not (Q77)", () => {
    const onSubmit = vi.fn();
    render(<ExtendDialog loans={[loan]} onOpenChange={() => undefined} onSubmit={onSubmit} busy={false} />);
    expect(screen.getByText("Annual Interest Rate (%)")).toBeTruthy();
    expect(screen.getByText("Annual Commission Rate (%)")).toBeTruthy();
    fireEvent.change(screen.getByRole("spinbutton", { name: /Interest/ }), { target: { value: "2" } });
    fireEvent.change(screen.getByRole("spinbutton", { name: /Commission/ }), { target: { value: "1" } });
    fireEvent.click(screen.getByRole("button", { name: "Extend" }));
    expect(onSubmit).toHaveBeenLastCalledWith(expect.objectContaining({ tds_flag: false, commission_rate: "1" }));
    fireEvent.click(screen.getByLabelText("TDS"));
    expect(screen.getByText("Annual Commission Rate (%)")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Extend" }));
    expect(onSubmit).toHaveBeenLastCalledWith(expect.objectContaining({ tds_flag: true, commission_rate: "1" }));
    fireEvent.change(screen.getByRole("spinbutton", { name: /Commission/ }), { target: { value: "" } });
    expect((screen.getByRole("button", { name: "Extend" }) as HTMLButtonElement).disabled).toBe(true); // a rate is needed
  });
});

/** Three active loans: two of one borrower, one of another, sent as one pending report. */
async function twoBorrowerReport() {
  const active = (await listAllLoans()).filter((l) => l.status === "Active" && l.reference_id && l.due_date);
  const first = active[0]!;
  const sameBorrower = active.find((l) => l !== first && l.borrower_name === first.borrower_name);
  const other = active.find((l) => l.borrower_name !== first.borrower_name)!;
  const refs = [first, sameBorrower ?? active.find((l) => l !== first && l !== other)!, other].map(
    (l) => l.reference_id!,
  );
  const { report_id } = await sendForApproval({
    mode: "Monthly",
    interest_rate: "12",
    commission_rate: "3",
    extension_period: 3,
    extension_period_unit: "months",
    tds_flag: false,
    records: refs.map((reference_id) => ({ reference_id })),
  });
  const report = await getApproval(report_id);
  expect(new Set(report.records.map((r) => r.borrower_name.trim().toLowerCase())).size).toBeGreaterThan(1); // two borrowers, not one
  return report;
}

const TEXT_COLUMNS = [
  "Depositor",
  "Amount",
  "New Giving Date",
  "New Due Date",
  "Period",
  "Interest Amount",
  "Commission Amount",
  "CHQ Amount",
  "TDS Amount",
];

describe("the report in borrower sections, on screen (Q105 to Q107)", () => {
  it("shows the nine columns in that order and no Ref ID, Borrower, old date, Unit or rate column", async () => {
    const report = await seedExtension();
    await openScreen("Approvals");
    await openReport(report.report_id);
    const heads = [
      ...screen.getByRole("region", { name: `Rows of ${report.report_id}` }).querySelectorAll("thead th"),
    ].map((th) => th.textContent);
    expect(heads).toEqual(TEXT_COLUMNS);
    const row = rowOf(report.records[0]!.reference_id!);
    expect(row.querySelectorAll("td")).toHaveLength(9);
    expect(row.textContent).not.toContain(report.records[0]!.reference_id!); // the Ref ID stays in labels and attributes
    expect(row.textContent).toContain("3M"); // Period reads 3M, not "3 months"
  });

  it("groups by borrower A to Z: a header with the name and the total rate, the rows, a subtotal, then one grand total that is the sum", async () => {
    const report = await twoBorrowerReport();
    await openScreen("Approvals");
    await openReport(report.report_id);
    const names = [...new Set(report.records.map((r) => r.borrower_name))];
    const headers = screen.getAllByTestId("section-header");
    expect(headers.map((h) => h.querySelector("span")!.textContent)).toEqual(
      [...names].sort((a, b) => a.localeCompare(b, "en", { sensitivity: "base" })),
    );
    for (const h of headers) expect(h.textContent).toContain("Total Interest Rate 15% p.a."); // 12 + 3
    const subtotals = screen.getAllByTestId("subtotal-row");
    expect(subtotals).toHaveLength(names.length);
    const bodies = [...document.querySelectorAll("tbody[data-section]")];
    for (const body of bodies) {
      const key = body.getAttribute("data-section")!;
      const mine = report.records.filter((r) => r.borrower_name.trim().toLowerCase() === key);
      expect(body.querySelectorAll("tr[data-record]")).toHaveLength(mine.length);
      const expected = totalsOfRows(mine);
      expect(body.querySelector("[data-testid=subtotal-row]")!.textContent).toContain(showMoney(expected.interest));
      expect(body.querySelector("[data-testid=subtotal-row]")!.textContent).toContain(showMoney(expected.amount));
    }
    const grand = totalsOfRows(report.records);
    const grandRow = screen.getByTestId("totals-row");
    expect(grandRow.textContent).toContain("Grand total");
    expect(grandRow.textContent).toContain(showMoney(grand.interest));
    expect(grandRow.textContent).toContain(showMoney(grand.cheque));
    // the grand total is the last thing in the table
    const table = grandRow.closest("table")!;
    expect(table.lastElementChild!.contains(grandRow)).toBe(true);
  });

  it("in Modify the rate inputs and the TDS tick join the Period cell's number box and months/days picker, which stay in the Period cell", async () => {
    const report = await seedExtension();
    const ref = report.records[0]!.reference_id!;
    await openScreen("Approvals");
    await openReport(report.report_id);
    fireEvent.click(button(/Modify/));
    const heads = [
      ...screen.getByRole("region", { name: `Rows of ${report.report_id}` }).querySelectorAll("thead th"),
    ].map((th) => th.textContent);
    expect(heads).toEqual([
      "Depositor",
      "Amount",
      "New Giving Date",
      "New Due Date",
      "Period",
      "Annual Interest Rate (%)",
      "Annual Commission Rate (%)",
      "TDS",
      "Interest Amount",
      "Commission Amount",
      "CHQ Amount",
      "TDS Amount",
    ]);
    const periodCell = screen.getByLabelText(`Period for ${ref}`).closest("td")!;
    expect(periodCell.contains(screen.getByLabelText(`Unit for ${ref}`))).toBe(true);
  });

  it("a changed row still shows old -> new for its due date and period where it did before", async () => {
    const report = await seedExtension();
    const saved = await saveModifications(report, [
      edit(report, 0, { extension_period: 10, extension_period_unit: "days" }),
    ]);
    await openScreen("Approvals");
    await openReport(saved.report_id);
    const text = rowOf(saved.records[0]!.reference_id!).textContent!;
    expect(text).toContain("3M → 10D");
    expect(text).toContain(
      `${formatDate(addToDate(saved.records[0]!.due_date!, 3, "months"))} → ${formatDate(saved.records[0]!.post_extension_due_date)}`,
    );
  });
});

describe("a rate change shows old -> new, as Period does (Q131)", () => {
  const pct = (text: string) => `${formatRate(parseRate(text)!)}%`;

  it("a row whose rates moved in Modify shows the old and new interest and commission rates under their amounts; an untouched row shows none", async () => {
    const report = await seedExtension();
    const [a, b] = report.records;
    const saved = await saveModifications(report, [edit(report, 0, { interest_rate: "0.5" })]);
    await openScreen("Approvals");
    await openReport(saved.report_id);
    const text = rowOf(a!.reference_id!).textContent!;
    expect(text).toContain(`Interest rate ${pct(a!.interest_rate)} → 0.5%`);
    expect(text).toContain(`Commission rate ${pct(a!.commission_rate)} → ${pct(saved.records[0]!.commission_rate)}`);
    expect(rowOf(b!.reference_id!).textContent).not.toMatch(/rate/i);
  });

  it("rateWasOf: the original pair when it differs from the row's, else null (equal, or a server with no originals)", () => {
    const row = (interest: string, commission: string, was?: [string, string] | null) =>
      ({
        interest_rate: interest,
        commission_rate: commission,
        original_interest_rate: was === undefined ? undefined : (was?.[0] ?? null),
        original_commission_rate: was === undefined ? undefined : (was?.[1] ?? null),
      }) as unknown as Parameters<typeof rateWasOf>[0];
    expect(rateWasOf(row("13.50", "4.50", ["12.00", "6.00"]))).toEqual({ interest: "12", commission: "6" });
    expect(rateWasOf(row("12.00", "6.00", ["12", "6"]))).toBeNull(); // same rate, written differently
    expect(rateWasOf(row("12.00", "6.00", null))).toBeNull();
    expect(rateWasOf(row("12.00", "6.00"))).toBeNull();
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
    expect(sheet.getAllByText(PENDING_BANNER).length).toBeGreaterThan(0); // one per section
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
    expect(sheet.getByText("Grand total")).toBeTruthy();
  });

  it("a row changed only in its rate carries the asterisk and the footnote (Q131)", async () => {
    const report = await seedExtension();
    const saved = await saveModifications(report, [edit(report, 0, { interest_rate: "0.5" })]);
    expect(saved.records[0]!.original_period ?? null).toBeNull(); // no period original: the rate alone moved
    renderPrint(saved.report_id);
    const sheet = within(await screen.findByRole("article", { name: "Loan interest report" }));
    const changed = document.querySelector(`.print-sheet tr[data-record="${saved.records[0]!.reference_id}"]`)!;
    expect(changed.textContent).toContain("*");
    expect(sheet.getByText("* changed after the report was made")).toBeTruthy();
    const untouched = document.querySelector(`.print-sheet tr[data-record="${saved.records[1]!.reference_id}"]`)!;
    expect(untouched.textContent).not.toContain("*");
  });

  it("prints the nine columns, one section per borrower, then the grand total, then the reference block ONCE, with no rates in it (Q105 to Q109)", async () => {
    const report = await twoBorrowerReport();
    renderPrint(report.report_id);
    const sheet = await screen.findByRole("article", { name: "Loan interest report" });
    const names = [...new Set(report.records.map((r) => r.borrower_name))];
    const heads = [...sheet.querySelectorAll("thead tr:last-child th")].map((th) => th.textContent);
    expect(heads).toEqual(names.flatMap(() => TEXT_COLUMNS)); // every section's table has the same header group
    const sections = [...sheet.querySelectorAll("section.print-section")];
    expect(sections).toHaveLength(names.length); // each after the first starts a page (index.css)
    expect(sections.map((s) => s.querySelector("[data-testid=section-header] span")!.textContent)).toEqual(
      [...names].sort((a, b) => a.localeCompare(b, "en", { sensitivity: "base" })),
    );
    for (const section of sections) {
      expect(section.querySelector("[data-testid=section-header]")!.textContent).toContain(
        "Total Interest Rate 15% p.a.",
      );
      expect(section.querySelectorAll("[data-testid=subtotal-row]")).toHaveLength(1);
      expect(section.querySelectorAll("table")).toHaveLength(1); // its own table, so its own header group
      expect(section.querySelectorAll("thead")).toHaveLength(1);
      expect(section.querySelector("tbody")!.lastElementChild!.getAttribute("data-testid")).toBe("subtotal-row"); // the section ends with its subtotal
    }
    const grand = sheet.querySelector("[data-testid=totals-row]")!;
    const reference = screen.getAllByTestId("report-reference");
    expect(reference).toHaveLength(1); // once
    expect(sheet.querySelectorAll("tfoot")).toHaveLength(0); // a table footer would repeat on every page
    const follows = (a: Element, b: Element) =>
      Boolean(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING);
    const subtotals = sheet.querySelectorAll("[data-testid=subtotal-row]");
    expect(follows(subtotals[subtotals.length - 1]!, grand)).toBe(true); // the grand total ends the last table
    expect(sections[sections.length - 1]!.contains(grand)).toBe(true);
    expect(follows(grand, reference[0]!)).toBe(true); // the reference block comes after the grand total
    expect(follows(reference[0]!, sheet.querySelector("h1")!)).toBe(false); // and no longer heads the page
    const text = reference[0]!.textContent!;
    for (const label of ["Report", "Mode", "Status", "Created", "Last modified", "Approved"])
      expect(text).toContain(label);
    expect(text).not.toMatch(/%|rate/i); // no rates in the footer
    expect(sheet.textContent).not.toContain(report.records[0]!.reference_id!); // no Ref ID on paper
    expect(grand.textContent).toContain(showMoney(totalsOfRows(report.records).interest));
  });

  it("the pending banner is in the table header of every section, so it repeats on every printed page; an approved report has none", async () => {
    const report = await twoBorrowerReport();
    renderPrint(report.report_id);
    const sheet = await screen.findByRole("article", { name: "Loan interest report" });
    const banners = within(sheet).getAllByText(PENDING_BANNER);
    const sections = within(sheet).getAllByTestId("section-header");
    expect(banners).toHaveLength(sections.length); // one per section: each starts a page
    for (const banner of banners) expect(banner.closest("thead")).not.toBeNull();
    // The notes and the reference block are a row of the last table, under its header group.
    expect(within(sheet).getByTestId("report-reference").closest("table")!.querySelector("thead")).not.toBeNull();
  });

  it("the print rules put each borrower after the first on a new page and repeat the table header (index.css)", () => {
    const css = readFileSync(join(process.cwd(), "src/index.css"), "utf8");
    expect(css).toMatch(/\.print-sheet section\.print-section \+ section\.print-section\s*\{[^}]*break-before:\s*page/);
    expect(css).toMatch(/\.print-sheet thead\s*\{[^}]*display:\s*table-header-group/);
    expect(css).toMatch(/size:\s*A4 landscape/);
  });

  it("an approved report has no pending banner and names the role that approved it", async () => {
    const report = await modifiedPending();
    await actOnApproval(report, "approve", { force: true });
    renderPrint(report.report_id);
    const sheet = within(await screen.findByRole("article", { name: "Loan interest report" }));
    expect(sheet.queryByText(PENDING_BANNER)).toBeNull();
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
