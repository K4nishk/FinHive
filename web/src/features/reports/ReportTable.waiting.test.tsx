// @vitest-environment jsdom
// Review S2: while a changed row has no figures from the server (a half-typed period, a rate above
// the total: no preview is asked for), the subtotal and the grand total show "…", not a short sum.
import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import type { ReportRow } from "@/api/types";
import { startDraft } from "./modifyDraft";
import { ReportTable } from "./ReportTable";

function row(id: number): ReportRow {
  return {
    id,
    report_id: "RPT_20261214_1",
    reference_id: `2026_01_00${id}`,
    borrower_name: "Acme Ltd",
    depositor_name: `Dep ${id}`,
    depositor_group: null,
    amount: 100000,
    giving_date: "2026-01-01",
    due_date: "2026-04-01",
    extension_period: 3,
    extension_period_unit: "months",
    interest_rate: "12.00",
    commission_rate: "3.00",
    tds_flag: false,
    interest_amount: "3000.00",
    commission_amount: "750.00",
    tds_amount: "0.00",
    chq_amount: "3000.00",
    post_extension_giving_date: "2026-04-01",
    post_extension_due_date: "2026-07-01",
    paidoff_date: null,
    row_version: 1,
  };
}

afterEach(cleanup);

describe("the totals while a changed row has no figures yet", () => {
  const records = [row(1), row(2)];

  function shownTotals(edit: (draft: ReturnType<typeof startDraft>) => void) {
    const draft = startDraft(records);
    edit(draft);
    render(<ReportTable records={records} draft={draft} onRow={() => {}} previews={{}} />);
    return {
      subtotal: screen.getByTestId("subtotal-row").textContent ?? "",
      grand: within(screen.getByTestId("totals-row")).getByText("Grand Total").parentElement!.textContent ?? "",
    };
  }

  it("a rate above the total (no preview is asked for) makes the subtotal and grand total wait", () => {
    const { subtotal, grand } = shownTotals((d) => {
      d[1] = { ...d[1]!, interest: "99" };
    });
    expect(subtotal).toContain("…");
    expect(grand).toContain("…");
    expect(subtotal).not.toContain("3,000.00");
  });

  it("a half-typed period makes them wait too", () => {
    const { subtotal, grand } = shownTotals((d) => {
      d[2] = { ...d[2]!, period: "" };
    });
    expect(subtotal).toContain("…");
    expect(grand).toContain("…");
  });

  it("with no row changed the saved sums show", () => {
    const { subtotal, grand } = shownTotals(() => {});
    expect(subtotal).not.toContain("…");
    expect(subtotal).toContain("6,000.00");
    expect(grand).not.toContain("…");
  });
});
