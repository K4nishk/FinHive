// The Modify draft, as pure functions (rules 4 to 7 of REQ_APPROVALS_MODIFY.md). A draft holds the
// three cells Modify opens on every row: Period, Unit and TDS. Interest % and Comm % are locked to
// what was entered (Q78), so the draft does not hold them and the batch save never sends them. Nothing
// here talks to the server: each changed row's new figures come from the server's calculator
// (`useRowPreviews`), and only Save changes writes.
import type { ReportRow, ReportUnit, RowEdit } from "@/api/types";

export interface RowDraft {
  period: string; // text, so a half-typed value stays as typed
  unit: ReportUnit;
  tds: boolean;
}

export type Draft = Record<number, RowDraft>;

export function startDraft(records: ReportRow[]): Draft {
  const draft: Draft = {};
  for (const r of records) {
    draft[r.id!] = { period: String(r.extension_period), unit: r.extension_period_unit, tds: r.tds_flag };
  }
  return draft;
}

/** A whole number from 0 to 999, or null. */
export function periodOf(text: string): number | null {
  if (!/^\d{1,3}$/.test(text.trim())) return null;
  return Number(text.trim());
}

export function rowProblem(row: RowDraft): string | null {
  if (periodOf(row.period) === null) return "Period must be a whole number from 0 to 999.";
  return null;
}

export function isChanged(record: ReportRow, row: RowDraft): boolean {
  return (
    periodOf(row.period) !== record.extension_period ||
    row.unit !== record.extension_period_unit ||
    row.tds !== record.tds_flag
  );
}

export function changedRecords(records: ReportRow[], draft: Draft): ReportRow[] {
  return records.filter((r) => draft[r.id!] && isChanged(r, draft[r.id!]!));
}

/** Why Save changes is blocked, or null. The first problem among the changed rows. */
export function blockingMessage(records: ReportRow[], draft: Draft): string | null {
  for (const record of changedRecords(records, draft)) {
    const message = rowProblem(draft[record.id!]!);
    if (message) return `${record.reference_id}: ${message}`;
  }
  return null;
}

/** The changed rows only, each with all three cells (the route wants all three). */
export function editsOf(records: ReportRow[], draft: Draft): RowEdit[] {
  return changedRecords(records, draft).map((r) => {
    const row = draft[r.id!]!;
    return {
      record_id: r.id!,
      extension_period: periodOf(row.period)!,
      extension_period_unit: row.unit,
      tds_flag: row.tds,
    };
  });
}

/** Months and days together make the report "Both" (Q71). */
export function mixedUnits(records: { extension_period_unit: ReportUnit }[]): boolean {
  return new Set(records.map((r) => r.extension_period_unit)).size > 1;
}
