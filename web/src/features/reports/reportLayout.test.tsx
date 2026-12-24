// @vitest-environment jsdom
// Q191: the on-screen report and the printed sheet share one layout definition (reportColumns.tsx).
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import type { ReportDetail, ReportRow } from "@/api/types";
import { startDraft } from "./modifyDraft";
import { ReportSheet } from "./ReportPrintPage";
import { ReportTable } from "./ReportTable";
import { columnsOf, GRAND_TOTAL_LABEL, REPORT_COLUMNS, REPORT_LABELS, TOTAL_LABEL } from "./reportColumns";

afterEach(cleanup);

const LABELS = ["Amount", "Depositor", "Date", "Period", "New_Due", "Interest", "TDS", "CHQ", "Commission"];

function row(id: number, name: string): ReportRow {
  return {
    id,
    report_id: "RPT_20261217_001",
    reference_id: `2026_01_00${id}`,
    borrower_name: name,
    depositor_name: "A very long depositor name that must wrap inside its own cell",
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
  } as unknown as ReportRow;
}

const records = [row(1, "zed finance"), row(2, "asha traders")];
const report = {
  report_id: "RPT_1",
  status: "pending",
  mode: "Both",
  records,
  modified_at: null,
} as unknown as ReportDetail;

const headsOf = (root: ParentNode) => [...root.querySelectorAll("thead th")].map((th) => th.textContent);

describe("one layout for screen and paper (Q191)", () => {
  it("the shared definition holds the client's nine labels in order, New_Due and Commission spelt as asked", () => {
    expect(REPORT_LABELS).toEqual(LABELS);
  });

  // Q196 item 1: the report's total rate shows once, at the top of the page, not under each borrower.
  it("one rate line per page, above the first borrower, none under a borrower heading (screen and paper)", () => {
    for (const ui of [<ReportTable key="s" records={records} />, <ReportSheet key="p" report={report} />]) {
      const { unmount } = render(ui);
      const lines = screen.getAllByTestId("report-rate");
      expect(lines).toHaveLength(1);
      expect(lines[0]!.textContent).toBe("Total Annual Interest rate = 15%");
      const headings = [...document.querySelectorAll("[data-testid=borrower-heading], [data-testid=print-borrower]")];
      expect(headings).toHaveLength(2);
      for (const h of headings) expect(h.textContent!.toLowerCase()).not.toContain("rate");
      expect(lines[0]!.compareDocumentPosition(headings[0]!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
      unmount();
    }
  });

  // STACK-FIX 7 (client-feedback review S1): the client's complaint was numbers that did not fit. A
  // lakh or crore total must sit inside its money column on one line, at 1280 px and on A4. A browser is
  // not run here (the owner checks the print preview by eye), so the widths are checked by character
  // count: a money column's width is `calc(<n>ch + <padding>)`, and n must cover the widest total.
  const CRORE_TOTAL = "12,34,56,789.00";
  /** Width of a figure in `ch` (one digit): a digit is 1, a comma or a point about half. */
  const chOf = (text: string) => [...text].reduce((n, c) => n + (/\d/.test(c) ? 1 : 0.5), 0);
  const minChars = (width: string) => Number(/^calc\(([\d.]+)ch\b/.exec(width)?.[1] ?? 0);

  // Amount holds a crore-sized total. Interest, TDS, CHQ and Commission are a few per cent of it: they hold
  // 99,99,999.99 (just under a crore), which leaves the Depositor room to wrap by words (demo 4, owner).
  const LAKH_TOTAL = "99,99,999.99";
  it("Amount holds a crore-sized total (12,34,56,789.00); the other money columns hold 99,99,999.99", () => {
    const money = REPORT_COLUMNS.filter((c) => c.numeric);
    expect(money.map((c) => c.key)).toEqual(["amount", "interest", "tds", "cheque", "commission"]);
    const amount = money[0]!;
    expect(minChars(amount.width), amount.width).toBeGreaterThanOrEqual(chOf(CRORE_TOTAL));
    for (const c of money.slice(1))
      expect(minChars(c.width), `${c.key}: ${c.width}`).toBeGreaterThanOrEqual(chOf(LAKH_TOTAL));
  });

  // Q196 item 3: the nine columns fit the A4 printable width, by arithmetic. A column is `calc(<n>ch + <p>px)`,
  // or `auto` (the Depositor, which takes what is left and wraps). One `ch` is a digit's width: 0.6 em is
  // wider than any common sans-serif digit (about 0.55 em), so the sum below is on the safe side.
  const cssText = readFileSync(join(process.cwd(), "src/index.css"), "utf8");
  const MM_PX = 96 / 25.4;
  const pageMargin = Number(/@page\s*{[^}]*?margin:\s*([\d.]+)mm/s.exec(cssText)?.[1]);
  const printableMm = 210 - 2 * pageMargin;
  const printFontPt = Number(/\.print-sheet\s*{[^}]*?font-size:\s*([\d.]+)pt/s.exec(cssText)?.[1]);
  const chPx = 0.6 * printFontPt * (96 / 72);
  /** About 18 characters at 8pt: a name wraps by words, never one letter per line (demo 4: it had ~30 px). */
  const MIN_DEPOSITOR_PX = 120;
  const fixedPx = (width: string) => {
    const m = /^calc\(([\d.]+)ch \+ ([\d.]+)px\)$/.exec(width);
    return m ? Number(m[1]) * chPx + Number(m[2]) : 0;
  };

  it("the print page on screen uses the paper's 8pt font, so the screen preview has the paper's columns", () => {
    const base = /(?:^|\n)\.print-sheet\s*{([^}]*)}/.exec(cssText)?.[1] ?? "";
    expect(base).toMatch(/font-size:\s*8pt/);
    const sheet = readFileSync(join(process.cwd(), "src/features/reports/ReportPrintPage.tsx"), "utf8");
    expect(sheet).not.toMatch(/print-sheet[^"]*\btext-xs\b/);
  });

  it("the A4 margins and the print font are read from the stylesheet (A4 portrait, 8pt)", () => {
    expect(printableMm).toBe(190);
    expect(printFontPt).toBe(8);
  });

  it("the date columns hold the widest date (31/12/2026) and Period holds 999M or Same day on two lines", () => {
    const widthOf = (key: string) => REPORT_COLUMNS.find((c) => c.key === key)!.width;
    expect(minChars(widthOf("date")), widthOf("date")).toBeGreaterThanOrEqual(chOf("31/12/2026"));
    expect(minChars(widthOf("newDue")), widthOf("newDue")).toBeGreaterThanOrEqual(chOf("31/12/2026"));
    expect(minChars(widthOf("period")), widthOf("period")).toBeGreaterThanOrEqual(chOf("999M"));
    expect(widthOf("depositor")).toBe("auto");
  });

  it("the nine columns, Commission included, fit the A4 printable width and leave the Depositor room to wrap", () => {
    const printablePx = printableMm * MM_PX;
    const fixed = REPORT_COLUMNS.reduce((sum, c) => sum + fixedPx(c.width), 0);
    expect(REPORT_COLUMNS.filter((c) => c.width === "auto").map((c) => c.key)).toEqual(["depositor"]);
    expect(
      fixed + MIN_DEPOSITOR_PX,
      `fixed ${fixed.toFixed(1)} px of ${printablePx.toFixed(1)} px`,
    ).toBeLessThanOrEqual(printablePx);
  });

  it("a deposits report with a new due date fits A4 too, and its cells still hold the widest figures", () => {
    const columns = columnsOf("deposits", true);
    expect(columns.map((c) => c.label)).toContain("New due date");
    const fixed = columns.reduce((sum, c) => sum + fixedPx(c.width), 0);
    expect(fixed + MIN_DEPOSITOR_PX, `fixed ${fixed.toFixed(1)} px`).toBeLessThanOrEqual(printableMm * MM_PX);
    const widest: Record<string, string> = { amount: "12,34,56,789", due: "31/12/2026", newDue: "31/12/2026" };
    for (const c of columns.filter((x) => x.numeric || x.key in widest))
      expect(minChars(c.width), `${c.key}: ${c.width}`).toBeGreaterThanOrEqual(chOf(widest[c.key] ?? "99,99,999"));
  });

  it("a crore-sized Grand Total is one unbroken, right-aligned cell, on screen and on paper", () => {
    const big = (id: number, name: string): ReportRow =>
      ({ ...row(id, name), amount: 123456789, interest_amount: "1234567.89", chq_amount: "1234567.89" }) as ReportRow;
    const rows = [big(1, "asha traders")];
    const bigReport = { ...report, records: rows } as unknown as ReportDetail;
    for (const ui of [<ReportTable key="s" records={rows} />, <ReportSheet key="p" report={bigReport} />]) {
      const { unmount } = render(ui);
      const grand = screen.getByTestId("totals-row");
      const amount = grand.querySelector("td")!;
      expect(amount.textContent).toBe(CRORE_TOTAL);
      expect(amount.className).toContain("whitespace-nowrap");
      expect(amount.className).toContain("text-right");
      unmount();
    }
  });

  it("the screen and the print sheet show the same labels in the same order", () => {
    const { unmount } = render(<ReportTable records={records} />);
    const onScreen = headsOf(document.body);
    unmount();
    render(<ReportSheet report={report} />);
    const onPaper = headsOf(document.body);
    expect(onScreen).toEqual(LABELS);
    expect(onPaper).toEqual([...LABELS, ...LABELS]); // one header group per borrower
  });

  it("screen: the heading is the name alone, bold italic underlined capitals, centred on a highlight", () => {
    render(<ReportTable records={records} />);
    const heading = screen.getAllByTestId("borrower-heading")[0]!;
    const name = heading.querySelector("span")!;
    expect(name.textContent).toBe("asha traders"); // as stored: capitals come from CSS, after escaping
    expect(heading.textContent).not.toContain("Borrower =");
    expect(name.className).toMatch(/font-bold/);
    expect(name.className).toMatch(/italic/);
    expect(name.className).toMatch(/underline/);
    expect(name.className).toMatch(/uppercase/);
    expect(heading.className).toMatch(/text-center/);
    expect(heading.className).toMatch(/bg-highlight/);
  });

  it("print: the same heading style", () => {
    render(<ReportSheet report={report} />);
    const h2 = screen.getAllByTestId("print-borrower")[0]!;
    expect(h2.className).toMatch(/text-center/);
    expect(h2.className).toMatch(/bg-highlight/);
    const name = h2.querySelector("span")!;
    for (const c of ["font-bold", "italic", "underline", "uppercase"]) expect(name.className).toContain(c);
  });

  it("each borrower ends with Total, the report with Grand Total, set apart by a blank spacer row, on screen and on paper", () => {
    for (const ui of [<ReportTable key="s" records={records} />, <ReportSheet key="p" report={report} />]) {
      const { unmount } = render(ui);
      const totals = screen.getAllByTestId("subtotal-row");
      expect(totals).toHaveLength(2);
      for (const t of totals) expect(t.textContent).toContain(TOTAL_LABEL);
      expect(TOTAL_LABEL).toBe("Total");
      expect(GRAND_TOTAL_LABEL).toBe("Grand Total");
      const grand = screen.getByTestId("totals-row");
      expect(within(grand).getByText("Grand Total")).toBeTruthy();
      const spacer = screen.getByTestId("grand-total-spacer");
      expect(spacer.nextElementSibling).toBe(grand); // the blank line comes right before it
      expect(spacer.textContent).toBe("");
      expect(document.body.textContent).not.toContain("Subtotal");
      unmount();
    }
  });

  it("names wrap inside their cell and numbers stay on one line, right-aligned (both views)", () => {
    for (const ui of [<ReportTable key="s" records={records} />, <ReportSheet key="p" report={report} />]) {
      const { unmount } = render(ui);
      const tr = document.querySelector("tr[data-record]")!;
      const cells = [...tr.querySelectorAll("td")];
      expect(cells).toHaveLength(9);
      const depositor = cells[1]!;
      expect(depositor.className).toContain("break-words");
      expect(depositor.className).not.toContain("whitespace-nowrap");
      for (const i of [0, 5, 6, 7, 8]) {
        expect(cells[i]!.className).toContain("whitespace-nowrap");
        expect(cells[i]!.className).toContain("text-right");
      }
      unmount();
    }
  });

  it("Modify keeps its controls and puts them beside Period", () => {
    const draft = startDraft(records);
    render(<ReportTable records={records} draft={draft} onRow={() => {}} previews={{}} />);
    expect(headsOf(document.body)).toEqual([
      "Amount",
      "Depositor",
      "Date",
      "Period",
      "Annual Interest Rate (%)",
      "Annual Commission Rate (%)",
      "Apply TDS",
      "New_Due",
      "Interest",
      "TDS",
      "CHQ",
      "Commission",
    ]);
    expect(screen.getAllByLabelText(/^Period for /)).toHaveLength(2);
  });

  it("Modify has one TDS column header: the tick box is headed Apply TDS (review N3)", () => {
    render(<ReportTable records={records} draft={startDraft(records)} onRow={() => {}} previews={{}} />);
    const heads = headsOf(document.body);
    expect(heads.filter((h) => h === "TDS")).toHaveLength(1);
    expect(heads).toContain("Apply TDS");
    expect(screen.getAllByRole("columnheader", { name: "TDS" })).toHaveLength(1);
  });

  // A Paid-off row has no new dates (the security is closed), and a security paid before its due date stores a
  // negative period (review N2). Both views show a dash for the dates and the size of the period.
  const paidOff = {
    ...row(1, "asha traders"),
    post_extension_giving_date: null,
    post_extension_due_date: null,
    extension_period: -5,
    extension_period_unit: "days",
    paidoff_date: "2026-03-27",
  } as unknown as ReportRow;
  const paidOffReport = { ...report, mode: "Paidoff", records: [paidOff] } as unknown as ReportDetail;

  it("a Paid-off row shows a dash for Date and New_Due and a dash for Period, on screen and on paper", () => {
    for (const ui of [<ReportTable key="s" records={[paidOff]} />, <ReportSheet key="p" report={paidOffReport} />]) {
      const { unmount } = render(ui);
      const cells = [...document.querySelector("tr[data-record]")!.querySelectorAll("td")].map((c) => c.textContent);
      expect(cells[2]).toBe("-"); // Date
      expect(cells[3]).toBe("-"); // Period: a Paid-off row has none (Q196)
      expect(cells[4]).toBe("-"); // New_Due
      unmount();
    }
  });

  it("a row with dates still shows them (the dash is only for no date)", () => {
    render(<ReportTable records={records} />);
    const cells = [...document.querySelector("tr[data-record]")!.querySelectorAll("td")].map((c) => c.textContent);
    expect(cells[2]).not.toBe("-");
    expect(cells[4]).not.toBe("-");
  });

  it("the paper is A4 portrait and prints the heading's background (print-color-adjust: exact)", () => {
    const css = readFileSync(join(process.cwd(), "src/index.css"), "utf8");
    expect(css).toMatch(/size:\s*A4 portrait/);
    expect(css).toMatch(/-webkit-print-color-adjust:\s*exact/);
    expect(css).toMatch(/[^-]print-color-adjust:\s*exact/);
  });
});
