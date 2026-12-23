// @vitest-environment jsdom
// OWASP A05 (lane 4b-2, lane RPT): a borrower named like markup shows as text on each screen this lane
// adds, and never becomes an element. One test per screen: Approvals, Reports, the print view. The
// borrower is a section header now (Q107), so the name is checked there, and in the Modify header too.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeAll, beforeEach, describe, expect, it } from "vitest";
import { App } from "@/App";
import { getApproval, listApprovals } from "@/api/approvals";
import { request, setPrototypeRole } from "@/api/client";
import { listAllSecurities } from "@/api/securities";
import { resetMock, setMockLatency } from "@/api/mockServer";
import { RoleProvider } from "@/auth/role";
import { ReportPrintPage } from "./ReportPrintPage";

const HOSTILE = "<img src=x onerror=alert(1)>";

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
afterEach(() => cleanup());

/** Renames one untouched security to the hostile text and sends it for extension: a pending report holds it. */
async function hostileReport() {
  const security = (await listAllSecurities()).find(
    (l) => l.status === "Active" && l.row_version === 1 && l.reference_id,
  )!;
  await request(`/api/securities/${security.reference_id}`, {
    method: "PATCH",
    ifMatch: `"v${security.row_version}"`,
    body: { borrower_name: HOSTILE },
  });
  const made = await request("/api/securities/extend", {
    method: "POST",
    body: {
      reference_ids: [security.reference_id],
      extension_period: 3,
      extension_period_unit: "months",
      interest_rate: "2",
      commission_rate: "0",
      tds_flag: false,
    },
  });
  const { report_id } = (await made.json()) as { report_id: string };
  expect((await getApproval(report_id)).records[0]!.borrower_name).toBe(HOSTILE); // the text is stored as typed
  return report_id;
}

const wrap = (children: React.ReactNode) => (
  <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    <RoleProvider>{children}</RoleProvider>
  </QueryClientProvider>
);

const noElementFromText = () => {
  expect(document.querySelector("img")).toBeNull();
  expect(document.querySelector("[onerror]")).toBeNull();
};

describe("hostile borrower names stay text", () => {
  it("Approvals: the report's rows show the name as typed and no img element exists", async () => {
    const id = await hostileReport();
    render(wrap(<App />));
    await screen.findByText("Showing 600 of 600 securities", {}, { timeout: 5000 });
    fireEvent.click(screen.getByRole("button", { name: "Approvals" }));
    fireEvent.click(await screen.findByRole("button", { name: new RegExp(id) }));
    await screen.findByRole("heading", { name: id });
    const cell = await screen.findByText(HOSTILE);
    expect(cell.textContent).toBe(HOSTILE);
    expect(cell.closest("tr[data-testid=section-header]")).not.toBeNull(); // the section header shows it
    noElementFromText();
    // Modify opens the same table with inputs: the header still holds the name as text
    fireEvent.click(screen.getByRole("button", { name: /Modify/ }));
    expect((await screen.findByText(HOSTILE)).textContent).toBe(HOSTILE);
    noElementFromText();
  });

  it("Reports: the calculator row and its security list show the name as typed and no img element exists", async () => {
    await hostileReport();
    render(wrap(<App />));
    await screen.findByText("Showing 600 of 600 securities", {}, { timeout: 5000 });
    fireEvent.click(screen.getByRole("button", { name: "Reports" }));
    fireEvent.change(await screen.findByLabelText("Annual Interest Rate (%)"), { target: { value: "2" } });
    fireEvent.change(screen.getByLabelText("Annual Commission Rate (%)"), { target: { value: "0" } });
    fireEvent.change(await screen.findByLabelText("Borrower"), { target: { value: HOSTILE } });
    await waitFor(() => expect(screen.getAllByText(HOSTILE).length).toBeGreaterThan(0));
    for (const found of screen.getAllByText(HOSTILE)) expect(found.textContent).toBe(HOSTILE);
    noElementFromText();
  });

  it("the print view: the sheet shows the name as typed and no img element exists", async () => {
    const id = await hostileReport();
    expect((await listApprovals("pending")).some((r) => r.report_id === id)).toBe(true);
    render(wrap(<ReportPrintPage reportId={id} />));
    const cell = await screen.findByText(HOSTILE);
    expect(cell.textContent).toBe(HOSTILE);
    expect(cell.closest("h2")!.getAttribute("data-testid")).toBe("print-borrower"); // text in the borrower's heading
    expect(document.querySelectorAll(".print-sheet h2 span")).toHaveLength(1); // the name: a text node only
    noElementFromText();
  });
});
