// Borrower sections of a report (Q107), as pure functions used by the screen table and the print page.
// Rows group on the borrower name, trimmed and case-insensitive; a section shows the most common
// spelling (a tie: the one met first in due-date order). Sections run A to Z by the shown name; rows
// inside a section run by new due date, then depositor. Each section has one total rate (interest +
// commission, Q113); if the rows ever disagree, every distinct total is shown. Money is the exact
// bigint arithmetic of `lib/money.ts`, never a float.
import type { ReportList, ReportRow, ReportUnit } from "@/api/types";
import { formatRate, parseRate, totalRateOf, totalsOf, type Totals } from "@/lib/money";

export interface Section {
  /** The grouping key: the borrower name trimmed and lower-cased. */
  key: string;
  /** The most common spelling in the group, trimmed. */
  name: string;
  /** Rows by new due date, then depositor. */
  rows: ReportRow[];
  /** Each distinct total rate of the rows, as text without trailing zeros, ascending. Usually one. */
  rateTotals: string[];
}

/** What a row contributes to a subtotal: its amount and the four derived figures (null = not worked out yet). */
export interface Figures {
  amount: number;
  interest: string | null;
  commission: string | null;
  tds: string | null;
  cheque: string | null;
}

/** A name with its outer spaces cut and every run of spaces inside it made one (review N3). */
const tidy = (name: string): string => name.trim().replace(/\s+/g, " ");

export const borrowerKey = (name: string): string => tidy(name).toLowerCase();

/**
 * The Period as the client reads it (Q196): `3M` for months, `10D` for days; a 0-day row keeps "Same day"; a
 * Paid-off row has no period, so it shows a dash. A negative stored period (a security paid before its due
 * date) reads as its size, never with a minus sign. Screen and print both call this one function.
 */
export const periodShort = (period: number, unit: ReportUnit, paidOff = false): string => {
  if (paidOff) return "-";
  const size = Math.abs(period);
  if (size === 0) return "Same day";
  return `${size}${unit === "months" ? "M" : "D"}`;
};

/** The row's saved figures, as a subtotal counts them. */
export const savedFigures = (r: ReportRow): Figures => ({
  amount: r.amount,
  interest: r.interest_amount ?? null,
  commission: r.commission_amount ?? null,
  tds: r.tds_amount ?? null,
  cheque: r.chq_amount ?? null,
});

const text = (value: string | null | undefined) => (value ?? "").trim().toLowerCase();

/** The new due date; a deposits row (the only one with a balance) moves no date, so its own due date. */
const sortDate = (r: ReportRow): string =>
  r.post_extension_due_date ?? (r.balance_amount != null ? r.due_date : null) ?? "";

/** New due date (a row without one last), then depositor, then reference id so the order is always the same. */
export function compareRows(a: ReportRow, b: ReportRow): number {
  const dueA = sortDate(a);
  const dueB = sortDate(b);
  if (dueA !== dueB) return dueA === "" ? 1 : dueB === "" ? -1 : dueA < dueB ? -1 : 1;
  const depositor = text(a.depositor_name).localeCompare(text(b.depositor_name), "en");
  if (depositor !== 0) return depositor;
  const ref = (a.reference_id ?? "").localeCompare(b.reference_id ?? "", "en");
  return ref !== 0 ? ref : (a.id ?? 0) - (b.id ?? 0);
}

/** The sections of a report, A to Z. The order of `records` does not matter. */
export function groupBorrowers(records: ReportRow[]): Section[] {
  const ordered = [...records].sort(compareRows);
  const groups = new Map<string, ReportRow[]>();
  for (const record of ordered) {
    const key = borrowerKey(record.borrower_name);
    const group = groups.get(key);
    if (group) group.push(record);
    else groups.set(key, [record]);
  }
  const sections: Section[] = [];
  for (const [key, rows] of groups) {
    sections.push({ key, name: mostCommonSpelling(rows), rows, rateTotals: rateTotalsOf(rows) });
  }
  return sections.sort(
    (a, b) =>
      a.name.localeCompare(b.name, "en", { sensitivity: "base" }) || (a.key < b.key ? -1 : a.key > b.key ? 1 : 0),
  );
}

/** The trimmed spelling the group uses most; on a tie, the one that comes first in due-date order (`rows` is in that order). */
function mostCommonSpelling(rows: ReportRow[]): string {
  const counts = new Map<string, number>(); // insertion order = first met first
  for (const row of rows) {
    const spelling = tidy(row.borrower_name);
    counts.set(spelling, (counts.get(spelling) ?? 0) + 1);
  }
  let best = "";
  let bestCount = 0;
  for (const [spelling, count] of counts) {
    if (count > bestCount) {
      best = spelling;
      bestCount = count;
    }
  }
  return best;
}

/** Each distinct total rate (interest + commission) of the rows, ascending, without trailing zeros. A report has one. */
export const rateTotalsOf = (rows: ReportRow[]): string[] => distinctRates(rows.map(totalRateOf));

function distinctRates(rates: (bigint | null)[]): string[] {
  const known = new Set(rates.filter((rate): rate is bigint => rate !== null));
  return [...known].sort((a, b) => (a < b ? -1 : a > b ? 1 : 0)).map(formatRate);
}

/** `Total Annual Interest rate = 15%`: the report's one total rate (interest + commission), shown once at the top (Q196). */
export function reportRateLine(rows: ReportRow[], list: ReportList = "securities"): string {
  if (list === "deposits") {
    // A deposit's two rates are set apart (no shared total), so both are shown.
    const rates = (pick: (r: ReportRow) => string) =>
      distinctRates(rows.map((r) => parseRate(pick(r))))
        .map((rate) => `${rate}%`)
        .join(" and ") || "not available";
    return `Annual Interest rate = ${rates((r) => r.interest_rate)} · Annual Commission rate = ${rates((r) => r.commission_rate)}`;
  }
  const totals = rateTotalsOf(rows).map((t) => `${t}%`);
  return `Total Annual Interest rate = ${totals.length > 0 ? totals.join(" and ") : "not available"}`;
}

/** Subtotal of a section or the grand total of a report: the same exact sum over whichever rows are given. */
export function totalsOfRows(rows: ReportRow[], figuresOf: (r: ReportRow) => Figures = savedFigures): Totals {
  return totalsOf(rows.map(figuresOf));
}
