// @vitest-environment jsdom
// Ask FinHive's proposal card says "Deposit" for a row of the Deposits list (Q220).
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { setTransportForTests } from "@/api/client";
import { AskPanel } from "./AskPanelLive";

afterEach(() => {
  cleanup();
  setTransportForTests(null);
});

async function card(
  list_name: "deposits" | "securities",
  reference_id: string | null,
  more: object = {},
  mode = "Monthly",
) {
  const answer = {
    turn_id: "turn-1",
    outcome: "answered",
    answer: "I drafted that extension.",
    can_confirm: true,
    proposal: {
      report_id: "RPT_20261224_1",
      list_name,
      mode,
      status: "pending",
      row_version: 1,
      records: [{ id: 1, reference_id, borrower_name: "zorbaxquill", amount: 125000, due_date: "2026-08-01", ...more }],
    },
  };
  setTransportForTests(
    async () => new Response(JSON.stringify(answer), { headers: { "Content-Type": "application/json" } }),
  );
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <AskPanel onClose={() => undefined} />
    </QueryClientProvider>,
  );
  fireEvent.change(screen.getByLabelText("Ask a question or give a task"), { target: { value: "extend it" } });
  fireEvent.click(screen.getByRole("button", { name: "Ask" }));
  return within(await screen.findByRole("region", { name: "Proposed change" }));
}

describe("the proposal card", () => {
  it("says Deposit for a deposit", async () => {
    const region = await card("deposits", "D2026_05_1");
    expect(region.getByText("zorbaxquill").closest("li")!.textContent).toContain("Deposit D2026_05_1 · zorbaxquill");
  });

  it("says Security for a security", async () => {
    const region = await card("securities", "2026_05_001");
    expect(region.getByText("zorbaxquill").closest("li")!.textContent).toContain("Security 2026_05_001 · zorbaxquill");
    expect(region.queryByText(/Deposit/)).toBeNull();
  });

  it("shows all that a new entry holds before it is confirmed", async () => {
    const more = {
      due_date: null,
      depositor_name: "quillon",
      borrower_group: "north",
      depositor_group: "south",
      post_extension_giving_date: "2026-05-01",
      post_extension_due_date: "2026-08-01",
    };
    const region = await card("deposits", null, more, "Create");
    for (const text of ["Depositor: QUILLON", "Borrower group: north", "Depositor group: south"])
      expect(region.getByText(text)).toBeTruthy();
    expect(region.getByText(/^Giving date: /)).toBeTruthy();
  });

  it("shows a changed depositor", async () => {
    const region = await card("securities", "2026_05_001", { depositor_name: "quillon" }, "Update");
    expect(region.getByText("Depositor: QUILLON")).toBeTruthy();
  });
});
