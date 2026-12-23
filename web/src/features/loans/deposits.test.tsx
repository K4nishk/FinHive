// @vitest-environment jsdom
// Q209: the Deposits tab is the same grid over its own list. It has no paid off, bulk or approval
// controls, and a row with a twin in the other list says so on both sides. Made-up data only.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeAll, beforeEach, describe, expect, it } from "vitest";
import { App } from "@/App";
import { listAllLoans } from "@/api/loans";
import { resetMock, setMockLatency } from "@/api/mockServer";
import { RoleProvider } from "@/auth/role";
import { byReference } from "./SpreadsheetTab";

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
    const deposits = await listAllLoans(undefined, "/api/deposits");
    const securities = await listAllLoans();
    expect(deposits.every((d) => d.reference_id.startsWith("D"))).toBe(true);
    expect(securities.some((s) => s.reference_id.startsWith("D"))).toBe(false);
    expect(footer()).toContain(`of ${deposits.length} deposits`);
  });

  it("offers New Deposit and no paid off, bulk or approval control", async () => {
    renderApp();
    await openDeposits();
    expect(screen.getByRole("button", { name: /New Deposit/ })).toBeTruthy();
    expect(screen.queryByRole("button", { name: /^Extend/ })).toBeNull();
    expect(screen.queryByRole("button", { name: /^Delete/ })).toBeNull();
    expect(document.querySelector(".ag-header-select-all")).toBeNull();
    expect(screen.queryByText("Approval")).toBeNull();
    fireEvent.click((await screen.findAllByRole("button", { name: /^Actions for deposit/ }))[0]!, { button: 0 });
    fireEvent.keyDown(screen.getAllByRole("button", { name: /^Actions for deposit/ })[0]!, { key: "Enter" });
    expect(await screen.findByRole("menuitem", { name: /Extend/ })).toBeTruthy();
    expect(screen.queryByRole("menuitem", { name: /paid off/i })).toBeNull();
  });

  it("creates a deposit under a deposit id", async () => {
    renderApp();
    await openDeposits();
    const before = (await listAllLoans(undefined, "/api/deposits")).length;
    fireEvent.click(screen.getByRole("button", { name: /New Deposit/ }));
    const fill = (label: string, value: string) =>
      fireEvent.change(screen.getByLabelText(label), { target: { value } });
    fill("Borrower", "made up one");
    fill("Borrower group", "made up group");
    fill("Depositor", "made up two");
    fill("Amount (₹, whole rupees)", "1234");
    fireEvent.click(screen.getByRole("button", { name: "Save deposit" }));
    await waitFor(() => expect(footer()).toContain(`of ${before + 1} deposits`));
    const made = (await listAllLoans(undefined, "/api/deposits")).find((d) => d.amount === 1234)!;
    expect(made.reference_id).toMatch(/^D\d{4}_\d{2}_\d+$/);
  });

  it("marks a twin on both sides", async () => {
    renderApp();
    await screen.findAllByText("Also in Deposits");
    await openDeposits();
    expect((await screen.findAllByText("Also in Securities")).length).toBeGreaterThan(0);
  });

  it("orders deposit ids by their numbers", () => {
    expect(["D2026_12_10", "D2026_12_2", "D2027_01_1"].sort(byReference)).toEqual([
      "D2026_12_2",
      "D2026_12_10",
      "D2027_01_1",
    ]);
  });
});
