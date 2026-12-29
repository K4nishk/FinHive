// @vitest-environment jsdom
// Saved report setups (Q239): save the inputs under a name, choose them again, replace, delete. The rates start
// empty until a person chooses (Q115), and the box never names a setup whose inputs are not on screen.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "@/App";
import { setPrototypeRole } from "@/api/client";
import { resetMock, setMockLatency } from "@/api/mockServer";
import { listSetups, saveSetup } from "@/api/reports";
import type { ReportSetupBody, Role } from "@/api/types";
import { RoleProvider } from "@/auth/role";
import { pick } from "@/test/pick";
import { SetupBar } from "./SetupBar";

const role = vi.hoisted(() => ({ now: null as Role | null }));
vi.mock("@/auth/role", async (original) => {
  const real = await original<typeof import("@/auth/role")>();
  return { ...real, useRole: () => (role.now ? { role: role.now, setRole: () => undefined } : real.useRole()) };
});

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
  role.now = null;
  window.history.replaceState(null, "", "/");
});
afterEach(cleanup);

const QUARTERLY: ReportSetupBody = {
  list_name: "deposits",
  name: "Quarterly, 12%",
  mode: "Daily",
  interest_rate: "12",
  commission_rate: "0.15",
  commission_per: "month",
  period: 90,
  unit: "days",
  tds: true,
  replace: false,
};
const wrap = (ui: React.ReactNode) =>
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <RoleProvider>{ui}</RoleProvider>
    </QueryClientProvider>,
  );
const box = (label: string | RegExp) => screen.getByLabelText(label) as HTMLInputElement;
const type = (label: string | RegExp, value: string) => fireEvent.change(box(label), { target: { value } });
const button = (name: string) => screen.getByRole("button", { name }) as HTMLButtonElement;
const setupBox = () => screen.getByRole("button", { name: /^Saved setup/ });

async function openReports() {
  wrap(<App />);
  fireEvent.click(screen.getByTitle("Reports"));
  await screen.findByRole("button", { name: "Save as setup" });
}

describe("saved report setups", () => {
  it("starts with empty rates, saves what is on screen and brings it back", async () => {
    await openReports();
    const [interest, commission] = [box(/^Annual interest/i), box(/^Annual commission/i)];
    expect([interest.value, commission.value]).toEqual(["", ""]);
    expect(button("Save as setup").disabled).toBe(true);

    fireEvent.change(interest, { target: { value: "12" } });
    fireEvent.change(commission, { target: { value: "1.5" } });
    fireEvent.click(button("Save as setup"));
    type("Name of the setup", "  Year   rate ");
    fireEvent.click(button("Save setup"));
    await waitFor(() => expect(setupBox().textContent).toContain("Year rate"));
    const [saved] = await listSetups();
    expect(saved).toMatchObject({
      name: "Year rate",
      list_name: "securities",
      interest_rate: "12",
      period: expect.any(Number),
    });

    // A change is no longer that setup; choosing it again brings its rates back.
    fireEvent.change(interest, { target: { value: "13" } });
    expect(setupBox().textContent).not.toContain("Year rate");
    pick("Saved setup", "1");
    expect(box(/^Annual interest/i).value).toBe("12");
    expect(setupBox().textContent).toContain("Year rate");
  });

  it("asks before it writes over a name, and deletes the chosen one", async () => {
    await saveSetup({
      ...QUARTERLY,
      list_name: "securities",
      mode: "Monthly",
      unit: "months",
      commission_per: "year",
      period: 3,
    });
    await openReports();
    await waitFor(() => expect(setupBox().textContent).toContain("Choose a setup"));
    pick("Saved setup", "1");
    expect(box(/^Annual interest/i).value).toBe("12");
    type(/^Annual interest/i, "14");
    fireEvent.click(button("Save as setup"));
    type("Name of the setup", "quarterly, 12%");
    expect(screen.getByRole("status").textContent).toContain("already saved");
    fireEvent.click(button("Replace setup"));
    await waitFor(async () => expect((await listSetups()).map((s) => s.interest_rate)).toEqual(["14"]));
    fireEvent.click(await screen.findByRole("button", { name: "Delete setup" }));
    await waitFor(async () => expect(await listSetups()).toEqual([]));
  });

  it("shows only the setups of its own list, and a viewer can neither save nor delete", async () => {
    await saveSetup(QUARTERLY);
    role.now = "viewer";
    const onChoose = vi.fn();
    wrap(<SetupBar list="deposits" inputs={null} onChoose={onChoose} />);
    await screen.findByText("Choose a setup");
    pick("Saved setup", "1");
    expect(onChoose).toHaveBeenCalledWith(expect.objectContaining({ name: "Quarterly, 12%", commission_per: "month" }));
    expect(screen.queryByRole("button", { name: "Save as setup" })).toBeNull();
    cleanup();
    role.now = null;
    wrap(<SetupBar list="securities" inputs={null} onChoose={onChoose} />);
    expect(await screen.findByText("None saved yet")).toBeTruthy();
  });
});
