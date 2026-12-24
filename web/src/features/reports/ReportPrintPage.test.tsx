// @vitest-environment jsdom
// The printed interest report in the client's layout (Q190): the title, the one total rate, the borrower's
// name above each borrower's table with the client's nine columns, and a footer of
// Mode, Modified and Status. Nothing else is on the sheet. The sheet is drawn from a plain report here;
// the stand-in server's reports are printed in reports.test.tsx.
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import type { ReportDetail } from "@/api/types";
import { showMoney } from "@/lib/money";
import { ReportSheet } from "./ReportPrintPage";

afterEach(cleanup);

const CLIENT_COLUMNS = ["Amount", "Depositor", "Date", "Period", "New_Due", "Interest", "TDS", "CHQ", "Commission"];

const row = (over: Record<string, unknown>) => ({
  id: 1,
  reference_id: "2026_05_001",
  borrower_name: "asha traders",
  depositor_name: "ravi",
  amount: 100000,
  interest_rate: "12",
  commission_rate: "3",
  extension_period: 3,
  extension_period_unit: "months",
  tds_flag: true,
  interest_amount: "3000.00",
  commission_amount: "750.00",
  tds_amount: "300.00",
  chq_amount: "2700.00",
  post_extension_giving_date: "2026-04-01",
  post_extension_due_date: "2026-07-01",
  ...over,
});

function reportOf(over: Record<string, unknown> = {}, records = defaultRecords()): ReportDetail {
  return {
    report_id: "RPT_20261217_001",
    status: "pending",
    mode: "Both",
    actor: "FORM",
    created_at: "2026-12-17T05:00:00Z",
    updated_at: "2026-12-17T05:00:00Z",
    expires_at: "2027-03-17T05:00:00Z",
    modified_at: "2026-12-17T08:35:00Z", // 14:05 in India
    modified_by_role: "bookkeeper",
    decided_by_role: null,
    records,
    ...over,
  } as unknown as ReportDetail;
}

function defaultRecords() {
  return [
    row({ id: 1, reference_id: "2026_05_001", borrower_name: "zed finance", depositor_name: "meera" }),
    row({
      id: 2,
      reference_id: "2026_05_002",
      borrower_name: "asha traders",
      depositor_name: "ravi",
      extension_period: 45,
      extension_period_unit: "days",
      original_period: 3, // changed after the report was made: no asterisk on this sheet
      interest_amount: "1500.00",
      tds_amount: "150.00",
      chq_amount: "1350.00",
      post_extension_due_date: "2026-05-16",
    }),
    row({
      id: 3,
      reference_id: "2026_05_003",
      borrower_name: "asha traders",
      depositor_name: "kiran",
      extension_period: 0,
      interest_amount: "0.00",
      commission_amount: "0.00",
      tds_amount: "0.00",
      chq_amount: "0.00",
    }),
  ];
}

const sheet = (report: ReportDetail) => {
  render(<ReportSheet report={report} />);
  return screen.getByRole("article", { name: "Security interest report" });
};

describe("the interest report on paper (Q190)", () => {
  it("the title is 'Interest Report <id>' with the id and no brackets", () => {
    const page = sheet(reportOf());
    expect(page.querySelector("h1")!.textContent).toBe("Interest Report RPT_20261217_001");
    expect(page.textContent).not.toContain("[");
  });

  it("the line under the title is 'Total Annual Interest rate = X%', X the report's one total rate", () => {
    const page = sheet(reportOf());
    expect(within(page).getByTestId("report-rate").textContent).toBe("Total Annual Interest rate = 15%");
    const title = page.querySelector("h1")!;
    expect(
      Boolean(
        title.compareDocumentPosition(within(page).getByTestId("report-rate")) & Node.DOCUMENT_POSITION_FOLLOWING,
      ),
    ).toBe(true);
  });

  it("each borrower has a centred heading (the name alone, no prefix) above that borrower's own table, A to Z", () => {
    const page = sheet(reportOf());
    const sections = [...page.querySelectorAll("section.print-section")];
    expect(sections.map((s) => s.querySelector("h2")!.textContent)).toEqual(["asha traders", "zed finance"]);
    for (const section of sections) {
      const heading = section.querySelector("h2")!;
      const table = section.querySelector("table")!;
      expect(heading.className).toContain("text-center");
      expect(Boolean(heading.compareDocumentPosition(table) & Node.DOCUMENT_POSITION_FOLLOWING)).toBe(true); // above
      expect(section.querySelectorAll("table")).toHaveLength(1);
    }
    expect(sections[0]!.querySelectorAll("tr[data-record]")).toHaveLength(2);
    expect(sections[1]!.querySelectorAll("tr[data-record]")).toHaveLength(1);
  });

  it("every table has the client's nine columns, in that order, spelled as the client wrote them", () => {
    const page = sheet(reportOf());
    const tables = [...page.querySelectorAll("table")];
    expect(tables).toHaveLength(2);
    for (const table of tables) {
      expect([...table.querySelectorAll("thead th")].map((th) => th.textContent)).toEqual(CLIENT_COLUMNS);
    }
  });

  it("a row reads in those columns: giving date, period in words, due date, interest, TDS, CHQ and commission", () => {
    const page = sheet(reportOf());
    const cells = (ref: string) =>
      [...page.querySelector(`tr[data-record="${ref}"]`)!.querySelectorAll("td")].map((td) => td.textContent);
    expect(cells("2026_05_001")).toEqual([
      "1,00,000.00",
      "meera",
      "1/4/2026", // post_extension_giving_date (the dates read as they do today)
      "3M",
      "1/7/2026",
      "3,000.00",
      "300.00", // TDS_amount
      "2,700.00", // CHQ_amount: the cheque amount (interest less TDS)
      "750.00", // Commision_amount
    ]);
    expect(cells("2026_05_002")[3]).toBe("45D");
    expect(cells("2026_05_003")[3]).toBe("Same day");
  });

  it("the footer is Mode, Modified and Status, once, after the last table", () => {
    const page = sheet(reportOf());
    const footer = within(page).getAllByTestId("report-reference");
    expect(footer).toHaveLength(1);
    const pairs = [...footer[0]!.querySelectorAll("dt")].map((dt) => [
      dt.textContent,
      dt.nextElementSibling!.textContent,
    ]);
    expect(pairs).toEqual([
      ["Mode", "Both"],
      ["Modified", "17 Dec 2026, 14:05 · Bookkeeper"],
      ["Status", "Pending"],
    ]);
    const tables = page.querySelectorAll("table");
    expect(
      Boolean(tables[tables.length - 1]!.compareDocumentPosition(footer[0]!) & Node.DOCUMENT_POSITION_FOLLOWING),
    ).toBe(true);
  });

  it("the modified time is India's clock whatever this computer's zone is", () => {
    const hostZone = process.env.TZ;
    process.env.TZ = "America/Los_Angeles";
    try {
      const page = sheet(reportOf({ modified_at: "2026-12-17T20:45:00Z", modified_by_role: "owner" })); // 18 Dec 02:15 IST
      expect(within(page).getByText("Modified").nextElementSibling!.textContent).toBe("18 Dec 2026, 02:15 · Owner");
    } finally {
      if (hostZone === undefined) delete process.env.TZ;
      else process.env.TZ = hostZone;
    }
  });

  it("a report never modified says 'Not modified'; a paid-off report says Paid-off; the status is the report's", () => {
    const page = sheet(reportOf({ modified_at: null, modified_by_role: null, mode: "Paidoff", status: "approved" }));
    const text = (label: string) => within(page).getByText(label, { selector: "dt" }).nextElementSibling!.textContent;
    expect(text("Modified")).toBe("Not modified");
    expect(text("Mode")).toBe("Paid-off");
    expect(text("Status")).toBe("Approved");
  });

  it("the mode label is Monthly or Daily for those reports", () => {
    for (const mode of ["Monthly", "Daily"]) {
      const page = sheet(reportOf({ mode }));
      expect(within(page).getByText("Mode", { selector: "dt" }).nextElementSibling!.textContent).toBe(mode);
      cleanup();
    }
  });

  it("each borrower's table ends with a subtotal row and the last table with the grand total (Q190a)", () => {
    const page = sheet(reportOf());
    const cells = (el: Element) => [...el.querySelectorAll("td")].map((td) => td.textContent);
    const sections = [...page.querySelectorAll("section.print-section")];
    const subtotals = within(page).getAllByTestId("subtotal-row");
    expect(subtotals).toHaveLength(2);
    // asha traders: 45 days + same day; zed finance: 3 months. Amount, label, a blank span over the dates and period, then Interest, TDS, CHQ, Commision.
    expect(cells(subtotals[0]!)).toEqual(["2,00,000.00", "Total", "", "1,500.00", "150.00", "1,350.00", "750.00"]);
    expect(cells(subtotals[1]!)).toEqual(["1,00,000.00", "Total", "", "3,000.00", "300.00", "2,700.00", "750.00"]);
    for (const [i, section] of sections.entries()) {
      expect(section.querySelector("tbody")!.lastElementChild).toBe(subtotals[i]); // the section ends with its subtotal
    }
    const grand = within(page).getAllByTestId("totals-row");
    expect(grand).toHaveLength(1);
    expect(cells(grand[0]!)).toEqual(["3,00,000.00", "Grand Total", "", "4,500.00", "450.00", "4,050.00", "1,500.00"]);
    expect(sections[1]!.contains(grand[0]!)).toBe(true); // it ends the last table
    expect(sections[0]!.contains(grand[0]!)).toBe(false);
    const footer = within(page).getByTestId("report-reference");
    expect(Boolean(grand[0]!.compareDocumentPosition(footer) & Node.DOCUMENT_POSITION_FOLLOWING)).toBe(true);
    expect(page.querySelector("tfoot")).toBeNull(); // a table footer would repeat on every printed page
    expect(cells(grand[0]!)[0]).toBe(showMoney(300000));
  });

  it("has no expiry date, no pending banner, no note and no asterisk", () => {
    const page = sheet(reportOf());
    expect(page.textContent).not.toMatch(/expire/i);
    expect(page.textContent).not.toMatch(/2027/); // the expiry is 17 Mar 2027
    expect(page.textContent).not.toContain("Pending approval");
    expect(page.textContent).not.toContain("*");
    expect(page.textContent).not.toMatch(/changed after|no new interest/i);
    for (const gone of ["Created", "Last modified", "Report"]) {
      expect(within(page).queryByText(gone, { selector: "dt" })).toBeNull();
    }
  });

  it("an approved report prints the same layout: no banner, the status in the footer", () => {
    const page = sheet(reportOf({ status: "approved", decided_by_role: "owner" }));
    expect(page.textContent).not.toContain("Pending approval");
    expect(within(page).getByText("Status", { selector: "dt" }).nextElementSibling!.textContent).toBe("Approved");
  });

  it("a hostile borrower or depositor name stays text (no element is made from it)", () => {
    const hostile = "<img src=x onerror=alert(1)>";
    const page = sheet(
      reportOf({}, [row({ borrower_name: hostile, depositor_name: hostile })] as unknown as ReturnType<
        typeof defaultRecords
      >),
    );
    expect(within(page).getAllByText(hostile)).toHaveLength(2); // the heading's name and the depositor cell
    expect(page.querySelector("h2")!.textContent).toBe(hostile);
    expect(page.querySelectorAll("img")).toHaveLength(0);
  });

  it("a borrower's heading never sits alone at the foot of a page, and the column headers repeat (index.css)", () => {
    const css = readFileSync(join(process.cwd(), "src/index.css"), "utf8");
    expect(css).toMatch(/\.print-sheet \.print-borrower\s*\{[^}]*break-after:\s*avoid/);
    expect(css).toMatch(/\.print-sheet thead\s*\{[^}]*display:\s*table-header-group/);
    expect(css).toMatch(/\.print-sheet section\.print-section \+ section\.print-section\s*\{[^}]*break-before:\s*page/);
    expect(css).toMatch(/size:\s*A4 portrait/);
  });
});

describe("the report page on a phone", () => {
  it("scrolls a wide table sideways on screen, and never on paper", () => {
    const table = sheet(reportOf()).querySelector("table")!;
    expect(table.className).toContain("min-w-[");
    expect(table.className).toContain("print:min-w-0");
    expect(table.parentElement!.className).toContain("overflow-x-auto");
  });
});
