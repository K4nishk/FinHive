// @vitest-environment jsdom
// Select all on the Securities grid takes only the rows in view (Q80): the header checkbox respects the
// filters and the quick search, and a later filter change drops selected rows it now hides.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeAll, beforeEach, describe, expect, it } from "vitest";
import { App } from "@/App";
import { listApprovals } from "@/api/approvals";
import { resetMock, setMockLatency } from "@/api/mockServer";
import { RoleProvider } from "@/auth/role";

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

const search = (text: string) =>
  fireEvent.change(screen.getByLabelText("Search all columns"), { target: { value: text } });
const shownCount = () => Number(/Showing (\d+) of/.exec(document.querySelector("footer")!.textContent!)![1]);

const headerBox = () => document.querySelector(".ag-header-select-all input[type=checkbox]") as HTMLInputElement;
const extendButton = () => screen.getByRole("button", { name: /^Extend/ });

/** The number in the Extend button: 1 for "Extend security", else the count in "Extend N securities". */
const extendCount = () =>
  Number(
    /Extend (\d+) securities/.exec(extendButton().textContent ?? "")?.[1] ??
      (/Extend security/.test(extendButton().textContent ?? "") ? 1 : NaN),
  );

async function reportsAfter(run: () => Promise<void>) {
  const before = new Set((await listApprovals("pending")).map((r) => r.report_id));
  await run();
  let made: Awaited<ReturnType<typeof listApprovals>> = [];
  await waitFor(async () => {
    made = (await listApprovals("pending")).filter((r) => !before.has(r.report_id));
    expect(made.length).toBe(1);
  });
  return made;
}

describe("select all selects only the rows in view (Q80)", () => {
  it("the header checkbox takes the filtered rows only, a narrower filter drops hidden rows, and Extend sends exactly the rows in view", async () => {
    renderApp();
    await screen.findByText("Showing 600 of 600 securities", {}, { timeout: 5000 });
    // A security already named by a pending report cannot be extended again, so a few in view may sit out.
    const awaiting = Number(/(\d+) awaiting approval/.exec(document.querySelector("footer")!.textContent!)![1]);

    search("pooja kumar");
    await waitFor(() => expect(shownCount()).toBeLessThan(600));
    const wide = shownCount();
    expect(wide).toBeGreaterThan(5);

    fireEvent.click(headerBox());
    await waitFor(() => expect(extendCount()).toBeGreaterThan(0));
    const selectedWide = extendCount();
    expect(selectedWide).toBeLessThanOrEqual(wide); // never the 596 hidden securities
    expect(selectedWide).toBeGreaterThanOrEqual(wide - awaiting);

    // Narrowing the search hides some selected rows: they leave the selection.
    search("pooja kumar Overdue");
    await waitFor(() => expect(shownCount()).toBeLessThan(wide));
    const narrow = shownCount();
    expect(narrow).toBeGreaterThan(0);
    await waitFor(() => expect(extendCount()).toBeLessThanOrEqual(narrow));
    expect(extendCount()).toBeLessThan(selectedWide);

    // Extend what is left: the dialog says the exact count and lists security ids (paid-off securities cannot be extended, so the rows kept are the active ones in view).
    const sent = extendCount();
    fireEvent.click(extendButton());
    const dialog = await screen.findByRole("dialog");
    // The rates start empty (Q115): the person types them.
    fireEvent.change(within(dialog).getByLabelText("Annual Interest Rate (%)"), { target: { value: "2" } });
    fireEvent.change(within(dialog).getByLabelText("Annual Commission Rate (%)"), { target: { value: "0" } });
    expect(dialog.textContent).toContain(sent === 1 ? "Extend " : `Extend ${sent} securities`);
    expect(dialog.textContent).toMatch(/Securities: \d{4}_\d{2}_\d{3}/);
    const made = await reportsAfter(async () => {
      await act(async () => {
        fireEvent.click(within(dialog).getByRole("button", { name: "Extend" }));
      });
      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    });
    expect(made).toHaveLength(1);
    expect(made[0]!.record_count).toBe(sent); // the ids sent are the ones in view, not 600
  });
});
