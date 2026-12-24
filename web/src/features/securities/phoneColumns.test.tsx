// @vitest-environment jsdom
// At phone width the lists show the borrower, the amount and the due date without a sideways scroll, and go back
// to the desktop columns when the window widens. Made-up data only.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ColDef } from "ag-grid-community";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "@/App";
import { resetMock, setMockLatency } from "@/api/mockServer";
import type { Security } from "@/api/types";
import { RoleProvider } from "@/auth/role";
import { PHONE_SELECTION, toPhoneColumns } from "./phoneColumns";

const DESKTOP: ColDef<Security>[] = [
  { field: "reference_id", pinned: "left", width: 160 },
  { field: "borrower_name", minWidth: 160 },
  { field: "borrower_group", width: 140 },
  { field: "amount", width: 140 },
  { field: "due_date", width: 120 },
  { field: "status", width: 120 },
  { colId: "actions", pinned: "right", width: 56 },
];
const idOf = (def: ColDef<Security>) => def.colId ?? def.field;

describe("toPhoneColumns", () => {
  const phone = toPhoneColumns(DESKTOP);
  const width = (id: string) => phone.find((def) => idOf(def) === id)!.width!;

  it("puts the borrower, the amount, the due date and the status first, and keeps every other column", () => {
    expect(phone.map(idOf)).toEqual([
      "borrower_name",
      "amount",
      "due_date",
      "status",
      "reference_id",
      "borrower_group",
      "actions",
    ]);
  });

  it("lets the reference scroll away (null: undefined would leave it pinned) and keeps the row menu in view", () => {
    expect(phone.find((def) => def.field === "reference_id")!.pinned).toBeNull();
    expect(phone.at(-1)!.pinned).toBe("right");
  });

  it("fits the tick box, the three columns and the row menu in a 390 px window", () => {
    const grid = 390 - 56 - 16 - 2; // the collapsed sidebar, the page's padding, the grid's border
    const used = PHONE_SELECTION.width! + width("borrower_name") + width("amount") + width("due_date");
    expect(used + width("actions")).toBeLessThanOrEqual(grid);
  });

  it("does not change the desktop columns it was given", () => {
    expect(DESKTOP[0]).toEqual({ field: "reference_id", pinned: "left", width: 160 });
  });
});

describe("the grid across the breakpoint", () => {
  let narrow = false;
  const listeners = new Set<() => void>();
  const resizeTo = (phone: boolean) =>
    act(() => {
      narrow = phone;
      listeners.forEach((listener) => listener());
    });

  beforeAll(() => {
    globalThis.ResizeObserver ??= class {
      observe() {}
      unobserve() {}
      disconnect() {}
    } as unknown as typeof ResizeObserver;
  });
  beforeEach(() => {
    narrow = false;
    setMockLatency(0);
    resetMock();
    vi.stubGlobal("matchMedia", (query: string) => ({
      get matches() {
        return query.includes("max-width") && narrow;
      },
      addEventListener: (_: string, listener: () => void) => listeners.add(listener),
      removeEventListener: (_: string, listener: () => void) => listeners.delete(listener),
    }));
  });
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  const firstColumns = () =>
    [...document.querySelectorAll(".ag-header-cell[col-id]")]
      .sort((a, b) => Number(a.getAttribute("aria-colindex")) - Number(b.getAttribute("aria-colindex")))
      .map((cell) => cell.getAttribute("col-id"))
      .slice(0, 3);

  const widthOf = (id: string) => document.querySelector<HTMLElement>(`.ag-header-cell[col-id="${id}"]`)!.style.width;

  it.each(["Securities", "Deposits"])("%s: adapts both ways and keeps the ticked row", async (list) => {
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <RoleProvider>
          <App />
        </RoleProvider>
      </QueryClientProvider>,
    );
    fireEvent.click(screen.getByTitle(list));
    await waitFor(() => expect(document.querySelector(".ag-row .ag-checkbox-input")).toBeTruthy());
    const desktop = ["reference_id", "ag-Grid-SelectionColumn", "borrower_name"];
    expect(firstColumns()).toEqual(desktop);
    fireEvent.click(document.querySelector(".ag-row .ag-checkbox-input")!);
    await screen.findByRole("button", { name: "Report on 1 ticked" });

    resizeTo(true);
    await waitFor(() => expect(firstColumns()).toEqual(["ag-Grid-SelectionColumn", "borrower_name", "amount"]));
    expect(screen.getByRole("button", { name: "Report on 1 ticked" })).toBeTruthy();

    resizeTo(false);
    await waitFor(() => expect(firstColumns()).toEqual(desktop));
    // the two columns whose desktop settings name no width get it back
    expect(widthOf("borrower_name")).toBe("200px");
    expect(widthOf("ag-Grid-SelectionColumn")).toBe("50px");
    expect(screen.getByRole("button", { name: "Report on 1 ticked" })).toBeTruthy();
  });
});
