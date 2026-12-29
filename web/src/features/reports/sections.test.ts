import { describe, expect, it } from "vitest";
import type { ReportRow } from "@/api/types";
import { formatRate, parseInterestInput } from "@/lib/money";
import { borrowerKey, compareRows, groupBorrowers, periodShort, reportRateLine, totalsOfRows } from "./sections";

let next = 1;
function row(extra: Partial<ReportRow> = {}): ReportRow {
  const id = next++;
  return {
    id,
    report_id: "RPT_20261214_1",
    reference_id: `2026_01_${String(id).padStart(3, "0")}`,
    borrower_name: "Acme Ltd",
    depositor_name: "Dep",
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
    ...extra,
  };
}

describe("grouping on the borrower name (Q107)", () => {
  it("names that differ only in case and spaces are one section, shown with the most common spelling", () => {
    const sections = groupBorrowers([
      row({ borrower_name: "acme ltd" }),
      row({ borrower_name: "  Acme Ltd " }),
      row({ borrower_name: "ACME LTD" }),
      row({ borrower_name: "Acme Ltd" }),
      row({ borrower_name: "Zed Co" }),
    ]);
    expect(sections.map((s) => [s.name, s.rows.length])).toEqual([
      ["Acme Ltd", 4], // "Acme Ltd" twice once trimmed, "acme ltd" and "ACME LTD" once each
      ["Zed Co", 1],
    ]);
    expect(borrowerKey("  Acme LTD ")).toBe(borrowerKey("acme ltd"));
  });

  it("names that differ only in the spaces inside are one section, shown with single spaces (review N3)", () => {
    const sections = groupBorrowers([
      row({ borrower_name: "Acme  Ltd" }),
      row({ borrower_name: "Acme Ltd" }),
      row({ borrower_name: "acme \t  ltd" }),
      row({ borrower_name: "Acme Ltd " }),
    ]);
    expect(sections.map((s) => [s.name, s.rows.length])).toEqual([["Acme Ltd", 4]]);
    expect(borrowerKey("Acme   Ltd")).toBe(borrowerKey(" acme ltd "));
  });

  it("a tie takes the spelling that comes first in due-date order", () => {
    const sections = groupBorrowers([
      row({ borrower_name: "acme ltd", post_extension_due_date: "2026-09-01" }),
      row({ borrower_name: "ACME LTD", post_extension_due_date: "2026-08-01" }),
    ]);
    expect(sections).toHaveLength(1);
    expect(sections[0]!.name).toBe("ACME LTD"); // the 1 Aug row is met first
  });

  it("sections run A to Z by the shown name, whatever the case", () => {
    const names = groupBorrowers([
      row({ borrower_name: "zebra" }),
      row({ borrower_name: "Mango" }),
      row({ borrower_name: "apple" }),
      row({ borrower_name: "Banana" }),
    ]).map((s) => s.name);
    expect(names).toEqual(["apple", "Banana", "Mango", "zebra"]);
  });

  it("inside a section rows run by new due date, then depositor, a row with no due date last", () => {
    const rows = [
      row({ reference_id: "R5", depositor_name: "zoe", post_extension_due_date: "2026-07-01" }),
      row({ reference_id: "R4", depositor_name: "Amy", post_extension_due_date: null }),
      row({ reference_id: "R3", depositor_name: "amy", post_extension_due_date: "2026-08-01" }),
      row({ reference_id: "R2", depositor_name: "Bob", post_extension_due_date: "2026-07-01" }),
      row({ reference_id: "R1", depositor_name: "amy", post_extension_due_date: "2026-07-01" }),
    ];
    expect(groupBorrowers(rows)[0]!.rows.map((r) => r.reference_id)).toEqual(["R1", "R2", "R5", "R3", "R4"]);
    expect([...rows].sort(compareRows).map((r) => r.reference_id)).toEqual(["R1", "R2", "R5", "R3", "R4"]);
  });

  it("one borrower with many rows stays one section, in order, and the order does not depend on the input order", () => {
    const rows = Array.from({ length: 40 }, (_, i) =>
      row({ depositor_name: `dep ${String(i % 7)}`, post_extension_due_date: `2026-0${(i % 5) + 1}-15` }),
    );
    const forward = groupBorrowers(rows);
    const backward = groupBorrowers([...rows].reverse());
    expect(forward).toHaveLength(1);
    expect(forward[0]!.rows).toHaveLength(40);
    expect(backward[0]!.rows.map((r) => r.id)).toEqual(forward[0]!.rows.map((r) => r.id));
    const dues = forward[0]!.rows.map((r) => r.post_extension_due_date!);
    expect([...dues].sort()).toEqual(dues);
  });

  it("no rows, no sections", () => {
    expect(groupBorrowers([])).toEqual([]);
  });

  it("a hostile name is only ever a string", () => {
    const hostile = "<img src=x onerror=alert(1)>";
    const [section] = groupBorrowers([row({ borrower_name: hostile })]);
    expect(section!.name).toBe(hostile);
    expect(reportRateLine(section!.rows)).not.toContain("<");
  });
});

describe("the total rate of a section (Q107, Q113)", () => {
  it("is the interest rate plus the commission rate, one value for a section, without trailing zeros", () => {
    const [section] = groupBorrowers([
      row({ interest_rate: "12.00", commission_rate: "3.00" }),
      row({ interest_rate: "13.50", commission_rate: "1.50" }), // 13.5 + 1.5 = 15 too
    ]);
    expect(section!.rateTotals).toEqual(["15"]);
    expect(reportRateLine(section!.rows)).toBe("Total Annual Interest rate = 15%");
  });

  it("keeps a fractional total exact", () => {
    const [section] = groupBorrowers([row({ interest_rate: "7.25", commission_rate: "8.30" })]);
    expect(reportRateLine(section!.rows)).toBe("Total Annual Interest rate = 15.55%");
  });

  it("when the rows disagree, every distinct total is shown, never hidden", () => {
    const [section] = groupBorrowers([
      row({ interest_rate: "12", commission_rate: "3" }),
      row({ interest_rate: "10", commission_rate: "6" }),
      row({ interest_rate: "10", commission_rate: "5" }),
    ]);
    expect(section!.rateTotals).toEqual(["15", "16"]); // 15 appears twice but is listed once
    expect(reportRateLine(section!.rows)).toBe("Total Annual Interest rate = 15% and 16%");
  });

  it("formats rates in ten-thousandths without floats", () => {
    expect(formatRate(150000n)).toBe("15");
    expect(formatRate(135000n)).toBe("13.5");
    expect(formatRate(5n)).toBe("0.0005");
    expect(formatRate(0n)).toBe("0");
    expect(parseInterestInput("13.5")).toBe(135000n);
    expect(parseInterestInput("13.555")).toBeNull(); // the ledger keeps two places
    expect(parseInterestInput("-1")).toBeNull();
    expect(parseInterestInput("")).toBeNull();
  });
});

describe("subtotals and the grand total are exact sums", () => {
  it("add paise exactly where floats would drift, and the grand total is the sum of the subtotals", () => {
    const rows = [
      row({
        borrower_name: "A",
        amount: 100000,
        interest_amount: "0.10",
        commission_amount: "0.20",
        tds_amount: "0.01",
        chq_amount: "0.09",
      }),
      row({
        borrower_name: "a",
        amount: 250000,
        interest_amount: "0.20",
        commission_amount: "0.10",
        tds_amount: "0.02",
        chq_amount: "0.18",
      }),
      row({
        borrower_name: "B",
        amount: 5,
        interest_amount: "1234567.89",
        commission_amount: "0.07",
        tds_amount: "0.00",
        chq_amount: "1234567.89",
      }),
    ];
    const [a, b] = groupBorrowers(rows);
    expect(totalsOfRows(a!.rows)).toEqual({
      amount: "350000.00",
      interest: "0.30", // 0.1 + 0.2 is 0.30000000000000004 as floats
      commission: "0.30",
      tds: "0.03",
      cheque: "0.27",
    });
    expect(totalsOfRows(b!.rows).interest).toBe("1234567.89");
    const grand = totalsOfRows(rows);
    expect(grand.interest).toBe("1234568.19");
    expect(grand.amount).toBe("350005.00");
    const sum = (pick: (t: ReturnType<typeof totalsOfRows>) => string) =>
      [a!, b!].reduce((total, s) => total + BigInt(pick(totalsOfRows(s.rows)).replace(".", "")), 0n);
    expect(BigInt(grand.cheque.replace(".", ""))).toBe(sum((t) => t.cheque));
  });

  it("a figure that is not worked out yet counts as 0, and a different figure source can be given", () => {
    const rows = [row({ interest_amount: null }), row({ interest_amount: "10.00" })];
    expect(totalsOfRows(rows).interest).toBe("10.00");
    const totals = totalsOfRows(rows, (r) => ({
      amount: r.amount,
      interest: "1.00",
      commission: null,
      tds: null,
      cheque: null,
    }));
    expect(totals.interest).toBe("2.00");
  });
});

describe("the Period reads as 3M or 10D (Q196)", () => {
  it("months as <n>M, days as <n>D, and 0 keeps Same day", () => {
    expect(periodShort(3, "months")).toBe("3M");
    expect(periodShort(1, "months")).toBe("1M");
    expect(periodShort(10, "days")).toBe("10D");
    expect(periodShort(0, "days")).toBe("Same day");
    expect(periodShort(0, "months")).toBe("Same day");
  });

  it("a Paid-off row reads as a dash, whatever its stored period", () => {
    expect(periodShort(-5, "days", true)).toBe("-");
    expect(periodShort(3, "months", true)).toBe("-");
  });

  it("a size below zero never shows a minus sign", () => {
    expect(periodShort(-5, "days")).toBe("5D");
  });
});
