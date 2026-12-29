// @vitest-environment jsdom
// Q209: the Deposits tab is the same grid over its own list. Extend and paid off go to Approvals (Q222, Q223); there is
// no bulk delete, and a row with a twin in the other list says so on both sides. Made-up data only.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeAll, beforeEach, describe, expect, it } from "vitest";
import { App } from "@/App";
import { extendSecurities, listAllSecurities, requestPaidOff } from "@/api/securities";
import { resetMock, setMockLatency } from "@/api/mockServer";
import { RoleProvider } from "@/auth/role";
import { DEPOSITS } from "./ledger";
import { byReference } from "./SpreadsheetTab";
import { describeError } from "./useSecurities";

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
});
afterEach(cleanup);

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

const footer = () => document.querySelector("footer")!.textContent!;
const openDeposits = async () => {
  fireEvent.click(screen.getByTitle("Deposits"));
  await waitFor(() => expect(footer()).toMatch(/of \d+ deposits/));
};

describe("the Deposits tab", () => {
  it("lists the deposits and none of the securities", async () => {
    renderApp();
    await openDeposits();
    const deposits = await listAllSecurities(undefined, "/api/deposits");
    const securities = await listAllSecurities();
    expect(deposits.every((d) => d.reference_id.startsWith("D"))).toBe(true);
    expect(securities.some((s) => s.reference_id.startsWith("D"))).toBe(false);
    expect(footer()).toContain(`of ${deposits.length} deposits`);
  });

  it("offers Extend, paid off and the approval column, and no bulk delete", async () => {
    renderApp();
    await openDeposits();
    expect(screen.getByRole("button", { name: /New Deposit/ })).toBeTruthy();
    expect(screen.getByRole("button", { name: /^Extend deposit/ })).toBeTruthy();
    expect(screen.queryByRole("button", { name: /^Delete/ })).toBeNull();
    expect(screen.getByRole("button", { name: /^Report on all \d+ shown$/ })).toBeTruthy();
    fireEvent.click((await screen.findAllByRole("button", { name: /^Actions for deposit/ }))[0]!, { button: 0 });
    fireEvent.keyDown(screen.getAllByRole("button", { name: /^Actions for deposit/ })[0]!, { key: "Enter" });
    expect(await screen.findByRole("menuitem", { name: /Extend/ })).toBeTruthy();
    expect(screen.getByRole("menuitem", { name: /paid off/i })).toBeTruthy();
  });

  it("creates a deposit under a deposit id", async () => {
    renderApp();
    await openDeposits();
    const before = (await listAllSecurities(undefined, "/api/deposits")).length;
    fireEvent.click(screen.getByRole("button", { name: /New Deposit/ }));
    const fill = (label: string, value: string) =>
      fireEvent.change(screen.getByLabelText(label), { target: { value } });
    fill("Borrower", "made up one");
    fill("Borrower group", "made up group");
    fill("Depositor", "made up two");
    fill("Amount (₹, whole rupees)", "1234");
    fireEvent.click(screen.getByRole("button", { name: "Save deposit" }));
    await waitFor(() => expect(footer()).toContain(`of ${before + 1} deposits`));
    const made = (await listAllSecurities(undefined, "/api/deposits")).find((d) => d.amount === 1234)!;
    expect(made.reference_id).toMatch(/^D\d{4}_\d{2}_\d+$/);
  });

  it("marks a twin under its reference, on both sides, with no column of its own", async () => {
    renderApp();
    const cellOf = (mark: HTMLElement) => mark.closest("[col-id]")?.getAttribute("col-id");
    expect(cellOf((await screen.findAllByText("Also in Deposits"))[0]!)).toBe("reference_id");
    expect(screen.queryByText("Match")).toBeNull();
    await openDeposits();
    const marks = await screen.findAllByText("Also in Securities");
    expect(cellOf(marks[0]!)).toBe("reference_id");
    // only the marked row grows
    const height = (el: Element) => parseInt((el.closest(".ag-row") as HTMLElement).style.height, 10);
    const rows = [...document.querySelectorAll(".ag-row")].filter((r) => r.querySelector('[col-id="reference_id"]'));
    const plain = rows.find((r) => !r.textContent!.includes("Also in"))!;
    expect(height(marks[0]!)).toBeGreaterThan(height(plain.querySelector("[col-id]")!));
  });

  it("marks a deposit waiting for approval, and counts each list's own", async () => {
    renderApp();
    await waitFor(() => expect(footer()).toMatch(/\d+ awaiting approval/));
    const securitiesLine = /(\d+) awaiting approval/.exec(footer())![0];
    await openDeposits();
    expect(footer()).not.toContain("awaiting approval");
    cleanup();
    const [deposit] = await listAllSecurities(undefined, "/api/deposits");
    await extendSecurities(
      [deposit!],
      {
        extension_period: 3,
        extension_period_unit: "months",
        interest_rate: "12",
        commission_rate: "0",
        tds_flag: false,
      },
      "/api/deposits",
    );
    renderApp();
    await waitFor(() => expect(footer()).toContain(securitiesLine));
    await openDeposits();
    await waitFor(() => expect(footer()).toContain("1 awaiting approval"));
  });

  it("says why a ticked deposit that waits for approval cannot be extended", async () => {
    const [deposit] = await listAllSecurities(undefined, "/api/deposits");
    const terms = { extension_period: 3, extension_period_unit: "months" as const, interest_rate: "12" };
    const extend = () =>
      extendSecurities([deposit!], { ...terms, commission_rate: "0", tds_flag: false }, "/api/deposits");
    await extend();
    renderApp();
    await openDeposits();
    await waitFor(() => expect(footer()).toContain("1 awaiting approval"));
    expect(screen.queryByText(/ticked deposit waits/)).toBeNull();
    fireEvent.click(document.querySelector(".ag-header-select-all input[type=checkbox]")!);
    expect((await screen.findByText(/ticked deposit waits/)).textContent).toBe(
      "1 ticked deposit waits for approval. Approve or reject that report first, then extend.",
    );

    // a page that does not know it yet: the server refuses, in plain words
    const refusal = await extend().catch((error: unknown) => error);
    expect(describeError(refusal, deposit!.reference_id, "Nothing was extended.", DEPOSITS)).toBe(
      `Deposit ${deposit!.reference_id}: a report with it waits for approval. Approve or reject that report first. Nothing was extended.`,
    );
  });

  it("calls a paid-off report Paid-off in Approvals, as the printed page does", async () => {
    const [deposit] = await listAllSecurities(undefined, "/api/deposits");
    const id = await requestPaidOff(
      deposit!.reference_id,
      { paidoff_date: "2026-12-01", interest_rate: "12", commission_rate: "0", tds_flag: false },
      "/api/deposits",
    );
    renderApp();
    fireEvent.click(screen.getByTitle("Approvals"));
    fireEvent.click(await screen.findByText(id));
    expect((await screen.findByLabelText("Report mode")).textContent).toBe("Paid-off");
  });

  it("orders deposit ids by their numbers", () => {
    expect(["D2026_12_10", "D2026_12_2", "D2027_01_1"].sort(byReference)).toEqual([
      "D2026_12_2",
      "D2026_12_10",
      "D2027_01_1",
    ]);
  });
});
