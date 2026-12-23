// @vitest-environment jsdom
// A smoke test in a simulated DOM: the whole app renders, the grid loads every mock security through
// the cursor pages, AG Grid logs no error, and a viewer loses the write controls (decision Q34).
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import { App } from "./App";
import { RoleProvider } from "./auth/role";

beforeAll(() => {
  // jsdom has no layout engine; AG Grid only needs these to exist.
  globalThis.ResizeObserver ??= class {
    observe() {}
    unobserve() {}
    disconnect() {}
  } as unknown as typeof ResizeObserver;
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

describe("app smoke test", () => {
  it("loads all 600 mock securities with no AG Grid error, and a viewer gets no write controls", async () => {
    const errors = vi.spyOn(console, "error");
    const warnings = vi.spyOn(console, "warn");
    renderApp();

    expect(await screen.findByText("Showing 600 of 600 securities", {}, { timeout: 5000 })).toBeTruthy();
    expect(screen.getByRole("button", { name: /New security/ })).toBeTruthy();
    expect(screen.getByText("All changes saved")).toBeTruthy();

    await act(async () => {
      fireEvent.change(screen.getByLabelText("Prototype role"), { target: { value: "viewer" } });
    });
    expect(screen.queryByRole("button", { name: /New security/ })).toBeNull();
    expect(screen.queryByRole("button", { name: /Delete/ })).toBeNull();
    expect(screen.getByText("Read only")).toBeTruthy();

    const agProblems = [...errors.mock.calls, ...warnings.mock.calls]
      .map((call) => call.map(String).join(" "))
      .filter((text) => /AG Grid/i.test(text));
    expect(agProblems).toEqual([]);
  });
});
