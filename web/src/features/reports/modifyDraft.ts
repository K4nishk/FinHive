// The Modify draft, as pure functions (rules 4 to 7 of REQ_APPROVALS_MODIFY.md, and Q113). A draft holds
// the cells Modify opens on every row: Period, Unit, TDS and the row's Annual Interest Rate. A report
// has ONE total rate (interest + commission) that never changes here: the row's Commission % is the
// total less the interest, shown read-only and never typed. Nothing here talks to the server: each
// changed row's new figures come from the server's calculator (`useRowPreviews`), and only Save
// changes writes. A deposits row is different (Q211): its two rates are set apart, so its draft also
// holds the commission rate as typed, and the interest rate has no total to stay under.
import type { ReportList, ReportRow, ReportUnit, RowEdit } from "@/api/types";
import { formatRate, parseInterestInput, parseRate, rateProblem, rateToSend, totalRateOf } from "@/lib/money";

export interface RowDraft {
  period: string; // text, so a half-typed value stays as typed
  unit: ReportUnit;
  tds: boolean;
  interest: string; // the Annual Interest Rate (%), as typed
  commission?: string; // deposits only: the Annual Commission Rate (%), as typed
}

export type Draft = Record<number, RowDraft>;

/** A stored rate ("12.00") as the input first shows it ("12"). */
export function rateText(stored: string): string {
  const scaled = parseRate(stored);
  return scaled === null ? stored : formatRate(scaled);
}

export function startDraft(records: ReportRow[], list: ReportList = "securities"): Draft {
  const draft: Draft = {};
  for (const r of records) {
    draft[r.id!] = {
      period: String(r.extension_period),
      unit: r.extension_period_unit,
      tds: r.tds_flag,
      interest: rateText(r.interest_rate),
      ...(list === "deposits" ? { commission: rateText(r.commission_rate) } : {}),
    };
  }
  return draft;
}

/** A whole number from 0 to 999, or null. */
export function periodOf(text: string): number | null {
  if (!/^\d{1,3}$/.test(text.trim())) return null;
  return Number(text.trim());
}

/** The typed Annual Interest Rate in ten-thousandths, or null when it is not a plain number with at most two decimals. */
export const interestOf = (row: RowDraft): bigint | null => parseInterestInput(row.interest);

/**
 * The row's Commission % while editing: its total rate less the typed interest rate, as text, or null
 * while the interest is not a number from 0 up to the total. A deposits row has its own typed rate.
 */
export function commissionText(record: ReportRow, row: RowDraft): string | null {
  if (row.commission !== undefined) {
    return rateToSend(row.interest) === null ? null : rateToSend(row.commission);
  }
  const total = totalRateOf(record);
  const interest = interestOf(row);
  if (total === null || interest === null || interest > total) return null;
  return formatRate(total - interest);
}

export function rowProblem(record: ReportRow, row: RowDraft): string | null {
  if (periodOf(row.period) === null) return "Period must be a whole number from 0 to 999.";
  if (row.commission !== undefined) {
    return rateProblem(row.interest, "interest") ?? rateProblem(row.commission, "commission");
  }
  const total = totalRateOf(record);
  const interest = interestOf(row);
  if (total !== null && (interest === null || interest > total))
    return `Annual Interest Rate must be a number from 0 to ${formatRate(total)} (the report's total rate), with at most two decimals.`;
  return null;
}

/** Did the typed interest rate move off what the row has? An unreadable one counts as a change, so Save says why it is blocked. */
const interestChanged = (record: ReportRow, row: RowDraft): boolean =>
  interestOf(row) !== parseRate(record.interest_rate);

const commissionChanged = (record: ReportRow, row: RowDraft): boolean =>
  row.commission !== undefined && parseInterestInput(row.commission) !== parseRate(record.commission_rate);

export function isChanged(record: ReportRow, row: RowDraft): boolean {
  return (
    periodOf(row.period) !== record.extension_period ||
    row.unit !== record.extension_period_unit ||
    row.tds !== record.tds_flag ||
    interestChanged(record, row) ||
    commissionChanged(record, row)
  );
}

export function changedRecords(records: ReportRow[], draft: Draft): ReportRow[] {
  return records.filter((r) => draft[r.id!] && isChanged(r, draft[r.id!]!));
}

/** Why Save changes is blocked, or null. The first problem among the changed rows. */
export function blockingMessage(records: ReportRow[], draft: Draft): string | null {
  for (const record of changedRecords(records, draft)) {
    const message = rowProblem(record, draft[record.id!]!);
    if (message) return `${record.reference_id}: ${message}`;
  }
  return null;
}

/**
 * The changed rows only, each with Period, Unit and TDS (the route wants all three) and, for a row whose
 * interest rate moved, the new `interest_rate`. A security's commission is never sent: the server sets it
 * to the row's total less the interest. A deposit whose rates moved sends both.
 */
export function editsOf(records: ReportRow[], draft: Draft): RowEdit[] {
  return changedRecords(records, draft).map((r) => {
    const row = draft[r.id!]!;
    const edit: RowEdit = {
      record_id: r.id!,
      extension_period: periodOf(row.period)!,
      extension_period_unit: row.unit,
      tds_flag: row.tds,
    };
    const interest = interestOf(row);
    if (interest !== null && (interestChanged(r, row) || commissionChanged(r, row))) {
      edit.interest_rate = formatRate(interest);
      if (row.commission !== undefined) edit.commission_rate = rateToSend(row.commission);
    }
    return edit;
  });
}

/** Months and days together make the report "Both" (Q71). */
export function mixedUnits(records: { extension_period_unit: ReportUnit }[]): boolean {
  return new Set(records.map((r) => r.extension_period_unit)).size > 1;
}
