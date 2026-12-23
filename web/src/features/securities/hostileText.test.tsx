// @vitest-environment jsdom
// Hostile text stays text (OWASP Top 10:2025 A05, wave 4b lane W-SEC). A security whose borrower and
// depositor are HTML and script is shown by the grid and typed into the New security dialog as the
// characters that were typed: no <img> and no <script> element appears, and nothing runs.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { provideGlobalGridOptions } from "ag-grid-community";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "@/App";
import { createSecurity } from "@/api/securities";
import { resetMock, setMockLatency } from "@/api/mockServer";
import { RoleProvider } from "@/auth/role";

const IMG = "<img src=x onerror=alert(1)>";
const SCRIPT = "<script>alert(1)</script>";
const GROUP = "Hostile Borrowers Ltd";

beforeAll(() => {
  globalThis.ResizeObserver ??= class {
    observe() {}
    unobserve() {}
    disconnect() {}
  } as unknown as typeof ResizeObserver;
  // jsdom has no layout, so the grid sees a 0-wide window and would draw only its first columns.
  // Draw every column, so the depositor cell is on the page.
  provideGlobalGridOptions({ suppressColumnVirtualisation: true });
});
beforeEach(() => {
  setMockLatency(0);
  resetMock();
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals(); // also after a failed assertion, so `alert` is never left stubbed
});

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

/** No element in `root` was made from the hostile text: an <img>, a <script>, an onerror handler. */
function expectNoElementFromText(root: ParentNode) {
  expect(root.querySelectorAll("img, script, iframe, object, embed")).toHaveLength(0);
  expect(root.querySelectorAll("[onerror], [onload], [onclick]")).toHaveLength(0);
}

const textOf = (el: Element) => el.textContent ?? "";

describe("hostile text stays text", () => {
  it("shows a security named with an <img onerror> and a <script> as the typed text in the grid", async () => {
    const alert = vi.fn();
    vi.stubGlobal("alert", alert);
    await createSecurity({
      borrower_name: IMG,
      borrower_group: GROUP,
      depositor_name: SCRIPT,
      depositor_group: GROUP,
      amount: 1000,
      giving_date: "2026-01-15",
      due_period: 3,
      due_date: null,
    });
    renderApp();
    await screen.findByText("Showing 601 of 601 securities", {}, { timeout: 5000 });
    fireEvent.change(screen.getByLabelText("Search all columns"), { target: { value: GROUP } });
    await screen.findByText("Showing 1 of 601 securities", {}, { timeout: 5000 });

    const grid = document.querySelector(".ag-root-wrapper")!;
    await waitFor(() => expect(textOf(grid)).toContain(IMG));
    // the text as typed, in the cells for borrower and depositor ...
    const cells = Array.from(grid.querySelectorAll("[role=gridcell]")).map(textOf);
    expect(cells).toContain(IMG);
    expect(cells).toContain(SCRIPT);
    // ... and nothing else came out of it
    expectNoElementFromText(document.body);
    expect(alert).not.toHaveBeenCalled();
  });

  it("keeps the hostile text as typed in the New security dialog, and the saved security reads back as text", async () => {
    const alert = vi.fn();
    vi.stubGlobal("alert", alert);
    renderApp();
    await screen.findByText("Showing 600 of 600 securities", {}, { timeout: 5000 });
    fireEvent.click(screen.getByRole("button", { name: /New security|Add/ }));
    const dialog = await screen.findByRole("dialog");

    fireEvent.change(within(dialog).getByLabelText("Borrower"), { target: { value: IMG } });
    fireEvent.change(within(dialog).getByLabelText("Borrower group"), { target: { value: GROUP } });
    fireEvent.change(within(dialog).getByLabelText("Depositor"), { target: { value: SCRIPT } });
    fireEvent.change(within(dialog).getByLabelText(/^Amount/), { target: { value: "1000" } });
    // the dialog shows what was typed as the value of a text box, never as an element
    expect((within(dialog).getByLabelText("Borrower") as HTMLInputElement).value).toBe(IMG);
    expect((within(dialog).getByLabelText("Depositor") as HTMLInputElement).value).toBe(SCRIPT);
    expectNoElementFromText(dialog);

    fireEvent.click(within(dialog).getByRole("button", { name: /^(Save|Create|Add)/ }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    await screen.findByText("Showing 601 of 601 securities", {}, { timeout: 5000 });

    fireEvent.change(screen.getByLabelText("Search all columns"), { target: { value: GROUP } });
    await screen.findByText("Showing 1 of 601 securities", {}, { timeout: 5000 });
    const grid = document.querySelector(".ag-root-wrapper")!;
    await waitFor(() => expect(textOf(grid)).toContain(IMG));
    expect(textOf(grid)).toContain(SCRIPT);
    expectNoElementFromText(document.body);
    expect(alert).not.toHaveBeenCalled();
  });
});
