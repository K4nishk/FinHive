// The rows of a report that has no Modify table (Create, Update, Delete, Paid off, Import replace):
// everything approval would write, so the owner never approves what he cannot see.
import type { ReportDetail, ReportList, ReportMode, ReportRecord, Security } from "@/api/types";
import { ledgerOf } from "@/features/securities/ledger";
import { useSecurities } from "@/features/securities/useSecurities";
import { addToDate } from "@/lib/dates";
import { formatDate, formatInr } from "@/lib/utils";
import { describeChange } from "./approvalFlow";

/** The date a row leaves behind: a Create with only a period works it out as approval does. */
const createdDue = (r: ReportRecord): string | null =>
  r.post_extension_due_date ??
  (r.due_period && r.post_extension_giving_date
    ? addToDate(r.post_extension_giving_date, r.due_period, "months")
    : null);

/**
 * The fields a Create, Update or Import replace row writes. `now` is the ledger's row while the report
 * still waits; a field it holds differently reads "old → new".
 */
export function fieldLines(mode: ReportMode, record: ReportRecord, now?: Security): string[] {
  const create = mode === "Create";
  const text = (value: string | null | undefined) => value || "none";
  const name = (value: string | null | undefined) => value?.toLocaleUpperCase("en") || "none"; // as in the lists
  const date = (value: string | null | undefined) => formatDate(value) || "none";
  const line = <T,>(label: string, show: (value: T) => string, next: T, old: T | undefined) =>
    now && show(old as T) !== show(next) ? `${label}: ${show(old as T)} → ${show(next)}` : `${label}: ${show(next)}`;
  const names = [
    line("Borrower", name, record.borrower_name, now?.borrower_name),
    line("Borrower group", text, record.borrower_group, now?.borrower_group),
    line("Depositor", name, record.depositor_name, now?.depositor_name),
    line("Depositor group", text, record.depositor_group, now?.depositor_group),
  ];
  const amount = line("Amount", formatInr, record.amount, now?.amount);
  // Approving an Update writes these three and leaves the groups and dates as they are.
  if (mode === "Update") return [names[0]!, names[2]!, amount];
  const giving = create ? record.post_extension_giving_date : record.giving_date;
  const due = create ? createdDue(record) : record.due_date;
  const dates = [line("Giving date", date, giving, now?.giving_date), line("Due date", date, due, now?.due_date)];
  // The borrower and the amount of a new row have their own columns.
  return create ? [...names.slice(1), ...dates] : [...names, amount, ...dates];
}

const writesFields = (mode: ReportMode) => mode === "Create" || mode === "Update" || mode === "Replace";

export function ChangeTable({ report }: { report: ReportDetail }) {
  const { mode, list_name: list } = report;
  // Only a waiting report has a "before": once decided, the ledger may already say the new values.
  const compare = report.status === "pending" && (mode === "Update" || mode === "Replace");
  const ledger = useSecurities(ledgerOf(list as ReportList), compare);
  const current = new Map(compare ? ledger.data?.map((s) => [s.reference_id, s]) : []);
  return (
    <div className="min-h-0 flex-1 overflow-auto rounded-md border border-border">
      {compare && ledger.isPending ? (
        <p className="p-2 text-sm text-muted-foreground">Loading the current values…</p>
      ) : null}
      {compare && ledger.isError ? (
        <p role="alert" className="p-2 text-sm text-destructive">
          The current values could not be loaded, so only the new ones are shown.
        </p>
      ) : null}
      <table className="w-full text-left text-sm">
        <thead className="sticky top-0 bg-muted text-xs text-muted-foreground">
          <tr>
            <th className="p-2 font-medium">Reference</th>
            <th className="p-2 font-medium">Borrower</th>
            <th className="p-2 text-right font-medium">Amount</th>
            <th className="p-2 font-medium">Due on</th>
            <th className="p-2 font-medium">Change</th>
          </tr>
        </thead>
        <tbody>
          {report.records.map((record, i) => (
            <tr key={`${record.reference_id}-${i}`} className="border-t border-border align-top">
              <td className="whitespace-nowrap p-2">{record.reference_id}</td>
              <td className="person-name p-2">{record.borrower_name}</td>
              <td className="whitespace-nowrap p-2 text-right">{formatInr(record.amount)}</td>
              <td className="whitespace-nowrap p-2">
                {formatDate(mode === "Create" ? createdDue(record) : record.due_date)}
              </td>
              <td className="p-2">
                {writesFields(mode) ? (
                  <ul>
                    {fieldLines(mode, record, current.get(record.reference_id ?? "")).map((text) => (
                      <li key={text}>{text}</li>
                    ))}
                  </ul>
                ) : (
                  describeChange(mode, record, list)
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
