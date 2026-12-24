// @vitest-environment jsdom
// The demo in the real app (jsdom): the panel docks beside the app, each Show me lands on the right
// screen with the right state, Reset restores the seed, and the presenter notes stay off until the
// owner switches them on.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeAll, beforeEach, describe, expect, it } from "vitest";
import { App } from "@/App";
import { getApproval, listApprovals } from "@/api/approvals";
import { listAllSecurities } from "@/api/securities";
import { resetMock, setMockLatency } from "@/api/mockServer";
import { seedSecurities } from "@/api/mockSeed";
import { RoleProvider } from "@/auth/role";
import { setDemoPace } from "./bus";
import { DEMO_STEPS } from "./steps";

beforeAll(() => {
  globalThis.ResizeObserver ??= class {
    observe() {}
    unobserve() {}
    disconnect() {}
  } as unknown as typeof ResizeObserver;
});
beforeEach(() => {
  setMockLatency(0);
  setDemoPace(0);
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

const LONG = { timeout: 20000 };
const panel = () => screen.getByRole("complementary", { name: "Guided demo" });
const activeScreen = () => document.querySelector("nav [aria-current='page']")?.textContent?.trim();
const role = () => (screen.getByLabelText("Prototype role") as HTMLSelectElement).value;
const stepNumber = () => within(panel()).getByText(/^Step \d+ of \d+$/).textContent;

async function openDemo() {
  renderApp();
  await screen.findByText("Showing 600 of 600 securities", {}, { timeout: 5000 });
  fireEvent.click(screen.getByRole("button", { name: /Demo/ }));
  return await screen.findByRole("complementary", { name: "Guided demo" }); // the panel is loaded on demand
}

async function press(label: string | RegExp) {
  const button = within(panel()).getByRole("button", { name: label });
  fireEvent.click(button);
  await waitFor(
    () => expect((within(panel()).getByRole("button", { name: label }) as HTMLButtonElement).disabled).toBe(false),
    LONG,
  );
}

const next = () => fireEvent.click(within(panel()).getByRole("button", { name: /Next/ }));

describe("guided demo panel", () => {
  it("opens docked beside the app, not as a modal, and Back, Next and the arrow keys move between steps", async () => {
    await openDemo();
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.queryByRole("alertdialog")).toBeNull();
    expect(screen.getByText("Showing 600 of 600 securities")).toBeTruthy(); // the app is still there
    expect(stepNumber()).toBe(`Step 1 of ${DEMO_STEPS.length}`);
    expect((within(panel()).getByRole("button", { name: /Back/ }) as HTMLButtonElement).disabled).toBe(true);

    next();
    expect(stepNumber()).toBe(`Step 2 of ${DEMO_STEPS.length}`);
    fireEvent.keyDown(window, { key: "ArrowRight" });
    expect(stepNumber()).toBe(`Step 3 of ${DEMO_STEPS.length}`);
    fireEvent.keyDown(window, { key: "ArrowLeft" });
    fireEvent.keyDown(window, { key: "ArrowLeft" });
    fireEvent.keyDown(window, { key: "ArrowLeft" }); // stops at the first step
    expect(stepNumber()).toBe(`Step 1 of ${DEMO_STEPS.length}`);
  });

  it("leaves the arrow keys alone while typing in a field", async () => {
    await openDemo();
    fireEvent.keyDown(screen.getByLabelText("Search all columns"), { key: "ArrowRight" });
    expect(stepNumber()).toBe(`Step 1 of ${DEMO_STEPS.length}`);
  });

  it("each Show me lands on the right screen in the right state, and Reset demo restores the seed", async () => {
    await openDemo();
    const seed = seedSecurities(600);
    const pendingBefore = (await listApprovals("pending")).length;
    const baseline = await listAllSecurities(); // the seed as served, with its approved extend applied
    const touched = new Set((await listAllSecurities()).filter((l) => l.row_version > 1).map((l) => l.reference_id)); // the seed's approved extend

    // 1. The ledger: a filtered grid and one amount saved in the background (+5,000).
    await press(/Show me/);
    expect(activeScreen()).toBe("Securities");
    expect((screen.getByLabelText("Search all columns") as HTMLInputElement).value).toBe("Active");
    const edited = (await listAllSecurities()).filter((l) => l.row_version > 1 && !touched.has(l.reference_id));
    expect(edited).toHaveLength(1);
    expect(edited[0]!.amount).toBe(seed.find((l) => l.reference_id === edited[0]!.reference_id)!.amount + 5000);
    expect(screen.getByText("All changes saved")).toBeTruthy();

    // 2. Roles: the run ends back as the owner, with the owner's controls.
    next();
    await press(/Show me/);
    expect(role()).toBe("owner");
    expect(screen.getByRole("button", { name: /New security/ })).toBeTruthy();

    // Deposits and People: each opens its own list.
    for (const name of ["Deposits", "People"]) {
      next();
      await press(/Show me/);
      expect(activeScreen()).toBe(name);
    }

    // 3. Extend one security (a pending report, Q74) and mark another paid off (a pending report).
    next();
    await press(/Show me/);
    expect(activeScreen()).toBe("Securities");
    const untouched = (await listAllSecurities()).filter(
      (l) =>
        l.row_version > 1 && !touched.has(l.reference_id) && !edited.some((e) => e.reference_id === l.reference_id),
    );
    expect(untouched).toHaveLength(0); // an extension waits for approval: no security changed
    const afterPaidOff = await listApprovals("pending");
    expect(afterPaidOff.filter((r) => r.mode === "Monthly" && r.record_count === 1)).toHaveLength(1);
    expect(afterPaidOff.filter((r) => r.mode === "Paidoff")).toHaveLength(1);

    // 4. Three securities wait for the owner's approval; none is gone yet.
    next();
    await press(/Show me/);
    const deletes = (await listApprovals("pending")).filter((r) => r.mode === "Delete");
    expect(deletes.some((r) => r.record_count === 3)).toBe(true);
    expect((await listAllSecurities()).length).toBe(600);
    expect(await screen.findByText(/awaiting approval/)).toBeTruthy();

    // 5. The owner meets the overlap warning; 6. approves anyway.
    next();
    await press(/Show me/);
    expect(activeScreen()).toBe("Approvals");
    expect(await screen.findByRole("alert")).toBeTruthy();
    expect(screen.getByText(/is also in pending report/)).toBeTruthy();
    next();
    await press(/Show me/);
    expect((await listApprovals("approved")).some((r) => r.mode === "Monthly" && r.record_count === 3)).toBe(true);

    // 7. Import: a preview with counts first, then Commit it.
    next();
    await press(/Show me/);
    expect(activeScreen()).toBe("Import");
    expect(screen.getByText(/5 new · 1 replace · 8 skipped/)).toBeTruthy();
    expect(screen.getByRole("button", { name: /Commit 6 rows/ })).toBeTruthy();
    await press(/Commit it/);
    expect((await listAllSecurities()).length).toBe(605);

    // 8. Export: the CSV with the formula guard.
    next();
    await press(/Show me/);
    expect(activeScreen()).toBe("Export");
    await waitFor(
      () => expect((screen.getByLabelText("Exported CSV") as HTMLTextAreaElement).value).toContain("'=sum(1+1)"),
      LONG,
    );

    // 9. Ask FinHive: two answers, one rated up and one rated down.
    next();
    await press(/Show me/);
    const ask = screen.getByRole("complementary", { name: "Ask FinHive" });
    expect(within(ask).getAllByRole("article")).toHaveLength(2);
    expect(within(ask).getByRole("button", { name: "Good answer", pressed: true })).toBeTruthy();
    expect(within(ask).getByRole("button", { name: "Poor answer", pressed: true })).toBeTruthy();

    // 10. Preferences: the Overdue colour is saved.
    next();
    await press(/Show me/);
    expect(activeScreen()).toBe("Preferences");
    await waitFor(
      () => expect(document.documentElement.style.getPropertyValue("--status-overdue-bg")).toBe("#0e7490"),
      LONG,
    );

    // Reset demo: the seed is back, as the owner on the securities screen, at step 1.
    await act(async () => {
      fireEvent.click(within(panel()).getByRole("button", { name: /Reset demo/ }));
    });
    expect(stepNumber()).toBe(`Step 1 of ${DEMO_STEPS.length}`);
    expect(activeScreen()).toBe("Securities");
    expect(role()).toBe("owner");
    expect(document.documentElement.style.getPropertyValue("--status-overdue-bg")).toBe("");
    await screen.findByText("Showing 600 of 600 securities", {}, LONG);
    expect(await listAllSecurities()).toEqual(baseline);
    expect((await listApprovals("pending")).length).toBe(pendingBefore);
    expect(await listApprovals("approved")).toHaveLength(1); // the seed's own approved report
  }, 120000);
});

describe("the report flow in the demo (the last three steps)", () => {
  it("makes a 7-security report, modifies three rows, prints it, and approves it with the 0-day security left alone", async () => {
    await openDemo();
    const baseline = new Map((await listAllSecurities()).map((l) => [l.reference_id, l]));
    for (let i = 0; i < 12; i += 1) next(); // the twelve earlier steps are walked by the test above

    // 11. Reports: seven securities, three months, sent.
    await press(/Show me/);
    expect(activeScreen()).toBe("Reports");
    const sent = (await listApprovals("pending")).filter((r) => r.record_count === 7);
    expect(sent).toHaveLength(1);
    expect(sent[0]).toMatchObject({ mode: "Monthly", actor: "FORM" });

    // 12. Approvals: three rows modified and saved; the report is now Both; the print view opens.
    next();
    await press(/Show me/);
    expect(activeScreen()).toBe("Approvals");
    const modified = await getApproval(sent[0]!.report_id);
    expect(modified.mode).toBe("Both");
    expect(modified.modified_by_role).toBe("owner");
    const changed = modified.records.filter((r) => r.original_period != null);
    expect(changed).toHaveLength(3);
    expect(changed.map((r) => [r.extension_period, r.extension_period_unit, r.tds_flag])).toEqual([
      [10, "days", false],
      [0, "months", false],
      [3, "months", true],
    ]);
    expect(await screen.findByText(/^Modified by owner, /)).toBeTruthy();
    expect(document.body.textContent).toContain("3M → 10D");
    await press(/Print view/);
    await waitFor(() => expect(window.location.pathname).toBe("/")); // the print route closes itself again

    // 13. The owner approves; the same-day security is as it was, and the others moved on.
    next();
    await press(/Show me/);
    expect((await getApproval(sent[0]!.report_id)).status).toBe("approved");
    const after = new Map((await listAllSecurities()).map((l) => [l.reference_id, l]));
    const sameDay = modified.records.find((r) => r.extension_period === 0)!.reference_id!;
    expect(after.get(sameDay)).toEqual(baseline.get(sameDay));
    const moved = modified.records.filter((r) => r.extension_period > 0).map((r) => r.reference_id!);
    expect(moved.every((ref) => after.get(ref)!.due_date !== baseline.get(ref)!.due_date)).toBe(true);
    expect((screen.getByLabelText("Search all columns") as HTMLInputElement).value).toBe(sameDay);
  }, 120000);
});

describe("presenter notes", () => {
  it("are off by default and show nothing; the owner can switch them on, and they follow the screen", async () => {
    renderApp();
    await screen.findByText("Showing 600 of 600 securities", {}, { timeout: 5000 });
    expect(screen.queryByRole("region", { name: "Presenter notes" })).toBeNull();
    const toggle = screen.getByLabelText("Presenter notes") as HTMLInputElement;
    expect(toggle.checked).toBe(false);

    fireEvent.click(toggle);
    const notes = await screen.findByRole("region", { name: "Presenter notes" }); // loaded on demand
    expect(notes.textContent).toMatch(/If-Match/);
    expect(notes.textContent).toMatch(/Mocked or guessed/);

    fireEvent.click(screen.getByRole("button", { name: "Import" }));
    expect(screen.getByRole("region", { name: "Presenter notes" }).textContent).toMatch(/W-I/);
  });

  it("never reach a bookkeeper or a viewer, even when left on", async () => {
    renderApp();
    await screen.findByText("Showing 600 of 600 securities", {}, { timeout: 5000 });
    fireEvent.click(screen.getByLabelText("Presenter notes"));
    expect(await screen.findByRole("region", { name: "Presenter notes" })).toBeTruthy();
    for (const next of ["bookkeeper", "viewer"]) {
      await act(async () => {
        fireEvent.change(screen.getByLabelText("Prototype role"), { target: { value: next } });
      });
      expect(screen.queryByRole("region", { name: "Presenter notes" })).toBeNull();
      expect(screen.queryByLabelText("Presenter notes")).toBeNull();
    }
  });

  it("have a note for every screen the app opens, saying what is real and what is mocked", async () => {
    const { PRESENTER_NOTES } = await import("./noteText");
    for (const id of ["securities", "approvals", "reports", "import", "export", "preferences", "admin", "ask"]) {
      expect(PRESENTER_NOTES[id]?.real.length).toBeGreaterThan(20);
      expect(PRESENTER_NOTES[id]?.mocked.length).toBeGreaterThan(20);
    }
  });
});
