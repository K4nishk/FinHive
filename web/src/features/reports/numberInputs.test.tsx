// @vitest-environment jsdom
// Lane RATE (Q114, Q115, Q116): the calculator's labels, empty rate fields and number boxes, and the
// Modify boxes (Period, Annual Interest Rate), tried with whole numbers, decimals, the limits and an
// empty field. `validity` is the browser's own check: a `step` of "0.1" would refuse 2.25 there.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeAll, beforeEach, describe, expect, it } from "vitest";
import { App } from "@/App";
import { getApproval, listApprovals } from "@/api/approvals";
import { resetMock, setMockLatency } from "@/api/mockServer";
import { setPrototypeRole } from "@/api/client";
import { RoleProvider } from "@/auth/role";
import { periodOf, rowProblem, startDraft } from "./modifyDraft";
import type { ReportRow } from "@/api/types";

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

async function openScreen(name: "Approvals" | "Reports") {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <RoleProvider>
        <App />
      </RoleProvider>
    </QueryClientProvider>,
  );
  await screen.findByText("Showing 600 of 600 securities", {}, { timeout: 5000 });
  fireEvent.click(screen.getByRole("button", { name }));
  if (name === "Reports") await screen.findByLabelText("Borrower group"); // the tab loads on demand
}

const INTEREST = "Annual Interest Rate (%)";
const COMMISSION = "Annual Commission Rate (%)";
const field = (label: string) => screen.getByLabelText(label) as HTMLInputElement;
const typeInto = (label: string, value: string) => fireEvent.change(field(label), { target: { value } });
const send = () => screen.getByRole("button", { name: /Send for approval/ }) as HTMLButtonElement;
const alerts = () => screen.queryAllByRole("alert").map((a) => a.textContent ?? "");

describe("the calculator: labels and empty rate fields (Q114, Q115)", () => {
  it("says Annual Interest Rate (%) and Annual Commission Rate (%), starts both empty, and asks for each by name", async () => {
    await openScreen("Reports");

    expect(field(INTEREST).value).toBe("");
    expect(field(COMMISSION).value).toBe("");
    expect(screen.queryByLabelText("Interest %")).toBeNull();
    expect(screen.queryByLabelText("Commission %")).toBeNull();

    typeInto("Borrower group", "bg2");
    expect(alerts()).toContain("Enter the annual interest rate.");
    expect(send().disabled).toBe(true);

    typeInto(INTEREST, "2");
    expect(alerts()).toContain("Enter the annual commission rate.");
    expect(send().disabled).toBe(true);
    expect(screen.queryAllByRole("checkbox", { name: /^Include / })).toHaveLength(0); // nothing is worked out yet

    typeInto(COMMISSION, "0");
    await waitFor(() => expect(screen.getAllByRole("checkbox", { name: /^Include / }).length).toBeGreaterThan(0));
    expect(alerts()).toEqual([]);
    await waitFor(() => expect(send().disabled).toBe(false));
  });
});

describe("the calculator names every problem at once, as the dialogs do (review N3)", () => {
  it("shows the interest and the commission message together while both boxes are empty", async () => {
    await openScreen("Reports");
    typeInto("Borrower group", "bg2");
    expect(alerts()).toEqual(["Enter the annual interest rate.", "Enter the annual commission rate."]);
  });

  it("shows the period message beside a rate message", async () => {
    await openScreen("Reports");
    typeInto("Borrower group", "bg2");
    typeInto("Period", "0");
    typeInto(INTEREST, "101");
    typeInto(COMMISSION, "0");
    expect(alerts()).toEqual([
      "Period must be 1 to 999. A same-day row (0) can only be set later, with Modify.",
      "Annual interest rate must be a number from 0 to 100, with at most two decimals.",
    ]);
  });
});

describe("the calculator's number boxes take what the server takes (Q116)", () => {
  it.each([INTEREST, COMMISSION])(
    "%s: the browser's own check takes whole numbers and decimals up to two places",
    async (label) => {
      await openScreen("Reports");
      for (const value of ["12", "12.5", "2.25", "0", "100", ".5"]) {
        typeInto(label, value);
        expect(field(label).validity.valid, `the browser refuses "${value}"`).toBe(true);
      }
    },
  );

  it.each(["101", "-1", "2.255", "2.2575"])(
    "an interest rate of %j is refused with the limits, and nothing is sent",
    async (value) => {
      await openScreen("Reports");
      typeInto("Borrower group", "bg2");
      typeInto(COMMISSION, "0");
      typeInto(INTEREST, value);
      expect(alerts()).toContain("Annual interest rate must be a number from 0 to 100, with at most two decimals.");
      expect(send().disabled).toBe(true);
    },
  );

  it.each(["12", "12.5", "2.25", "100", ".5"])("interest and commission of %j are worked out", async (value) => {
    await openScreen("Reports");
    typeInto("Borrower group", "bg2");
    typeInto(INTEREST, value);
    typeInto(COMMISSION, value);
    await waitFor(() => expect(screen.getAllByRole("checkbox", { name: /^Include / }).length).toBeGreaterThan(0));
    expect(alerts()).toEqual([]);
  });

  it.each(["1", "12", "999"])("Period takes %j", async (value) => {
    await openScreen("Reports");
    typeInto("Borrower group", "bg2");
    typeInto(INTEREST, "2");
    typeInto(COMMISSION, "0");
    typeInto("Period", value);
    expect(field("Period").validity.valid).toBe(true);
    await waitFor(() => expect(screen.getAllByRole("checkbox", { name: /^Include / }).length).toBeGreaterThan(0));
    expect(alerts()).toEqual([]);
  });

  it.each(["", "0", "12.5", "1000"])("Period refuses %j with its message", async (value) => {
    await openScreen("Reports");
    typeInto("Borrower group", "bg2");
    typeInto(INTEREST, "2");
    typeInto(COMMISSION, "0");
    typeInto("Period", value);
    expect(alerts().some((a) => a.startsWith("Period must be"))).toBe(true);
    expect(send().disabled).toBe(true);
  });
});

describe("Modify's number boxes (Q113, Q116)", () => {
  async function openModify() {
    const item = (await listApprovals("pending")).find((r) => r.mode === "Monthly" && r.record_count === 3)!;
    const report = await getApproval(item.report_id);
    await openScreen("Approvals");
    fireEvent.click(await screen.findByRole("button", { name: new RegExp(item.report_id) }));
    await screen.findByRole("heading", { name: item.report_id });
    fireEvent.click(screen.getByRole("button", { name: /Modify/ }));
    return report.records[0]!;
  }

  it("Period is a whole number from 0 to 999 and the Annual Interest Rate takes decimals: the browser's check agrees", async () => {
    const first = await openModify();
    const period = field(`Period for ${first.reference_id}`);
    const rate = field(`Annual Interest Rate (%) for ${first.reference_id}`);
    for (const value of ["0", "12", "999"]) {
      fireEvent.change(period, { target: { value } });
      expect(period.validity.valid, `the browser refuses a period of "${value}"`).toBe(true);
    }
    for (const value of ["12.5", "1000"]) {
      fireEvent.change(period, { target: { value } });
      expect(period.validity.valid).toBe(false); // a period is whole days or months
    }
    for (const value of ["0", "1", "1.5", "2.25", ".5"]) {
      fireEvent.change(rate, { target: { value } });
      expect(rate.validity.valid, `the browser refuses an interest rate of "${value}"`).toBe(true);
    }
  });
});

function row(extra: Partial<ReportRow> = {}): ReportRow {
  return {
    id: 1,
    report_id: "RPT_1",
    reference_id: "2025_01_001",
    borrower_name: "a",
    depositor_name: "b",
    depositor_group: null,
    amount: 100000,
    giving_date: "2025-01-01",
    due_date: "2025-04-01",
    extension_period: 3,
    extension_period_unit: "months",
    interest_rate: "2",
    commission_rate: "13",
    tds_flag: false,
    interest_amount: "500.00",
    commission_amount: "0.00",
    tds_amount: "0.00",
    chq_amount: "500.00",
    post_extension_giving_date: "2025-04-01",
    post_extension_due_date: "2025-07-01",
    paidoff_date: null,
    row_version: 1,
    ...extra,
  };
}

describe("Modify's typed text (a total rate of 15)", () => {
  const record = row();
  const draft = (changes: { period?: string; interest?: string }) => ({
    ...startDraft([record])[1]!,
    ...changes,
  });

  it.each(["0", "3", "12", " 12 ", "999", "007"])("a period of %j is read", (text) => {
    expect(periodOf(text)).not.toBeNull();
    expect(rowProblem(record, draft({ period: text }))).toBeNull();
  });

  it.each(["", "12.5", "1000", "-1", "abc", "1e2"])("a period of %j is refused", (text) => {
    expect(periodOf(text)).toBeNull();
    expect(rowProblem(record, draft({ period: text }))).toBe("Period must be a whole number from 0 to 999.");
  });

  it.each(["0", "12", "13.5", "2.25", " 2.25 ", ".5", "15"])("an Annual Interest Rate of %j is read", (text) => {
    expect(rowProblem(record, draft({ interest: text }))).toBeNull();
  });

  it.each(["", "2.255", "15.01", "-1", "abc"])("an Annual Interest Rate of %j is refused", (text) => {
    expect(rowProblem(record, draft({ interest: text }))).toMatch(
      /^Annual Interest Rate must be a number from 0 to 15 \(the report's total rate\), with at most two decimals\.$/,
    );
  });
});
