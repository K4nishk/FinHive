// The pending report's table, with the desktop's columns (Q75): Ref ID, borrower, depositor, amount,
// original and new giving and due dates, Rate %, Comm %, Period, Unit, TDS, Interest, Commission,
// TDS Amt and CHQ Amt, plus a totals row. It sits in its own box that scrolls sideways, so a phone
// keeps the whole width. With a draft it shows the Modify cells and each changed row's new figures.
import type { ReportRow, ReportUnit } from "@/api/types";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { showMoney, totalsOf } from "@/lib/money";
import { cn, formatDate } from "@/lib/utils";
import { isChanged, periodOf, previewRow, setTds, type Draft, type RowDraft } from "./modifyDraft";

export const periodText = (period: number, unit: ReportUnit) => (period === 0 ? "Same day" : `${period} ${unit}`);

/** What a row shows now: the saved values, or the draft's new ones while Modify is open. */
export interface RowView {
  period: number;
  unit: ReportUnit;
  tds: boolean;
  commissionRate: string;
  interest: string | null;
  commission: string | null;
  tdsAmount: string | null;
  cheque: string | null;
  newGiving: string | null;
  newDue: string | null;
}

export function viewOf(record: ReportRow, row?: RowDraft): RowView {
  const out = row && isChanged(record, row) ? previewRow(record, row) : null;
  if (out && row) {
    return {
      period: periodOf(row.period)!,
      unit: row.unit,
      tds: row.tds,
      commissionRate: row.commission,
      interest: out.interest,
      commission: out.commission,
      tdsAmount: out.tds,
      cheque: out.cheque,
      newGiving: out.newGiving,
      newDue: out.newDue,
    };
  }
  return {
    period: record.extension_period,
    unit: record.extension_period_unit,
    tds: record.tds_flag,
    commissionRate: record.commission_rate,
    interest: record.interest_amount,
    commission: record.commission_amount,
    tdsAmount: record.tds_amount,
    cheque: record.chq_amount,
    newGiving: record.post_extension_giving_date,
    newDue: record.post_extension_due_date,
  };
}

export function totalsFor(records: ReportRow[], draft?: Draft | null) {
  return totalsOf(
    records.map((r) => {
      const v = viewOf(r, draft?.[r.id!]);
      return { amount: r.amount, interest: v.interest, commission: v.commission, tds: v.tdsAmount, cheque: v.cheque };
    }),
  );
}

const head = "whitespace-nowrap p-2 font-medium";
const cell = "whitespace-nowrap p-2";
const num = "whitespace-nowrap p-2 text-right";

export function ReportTable(props: {
  records: ReportRow[];
  draft?: Draft | null;
  onRow?: (id: number, row: RowDraft) => void;
  /** An accessible name for the scroll box. */
  label?: string;
}) {
  const { records, draft, onRow } = props;
  const totals = totalsFor(records, draft);
  return (
    <div
      className="min-h-0 flex-1 overflow-auto rounded-md border border-border"
      role="region"
      aria-label={props.label ?? "Report rows"}
      tabIndex={0}
      data-testid="report-scroll"
    >
      <table className="w-full min-w-[1500px] text-left text-sm">
        <thead className="sticky top-0 bg-muted text-xs text-muted-foreground">
          <tr>
            <th className={head}>Ref ID</th>
            <th className={head}>Borrower</th>
            <th className={head}>Depositor</th>
            <th className={cn(head, "text-right")}>Amount</th>
            <th className={head}>Giving</th>
            <th className={head}>Due</th>
            <th className={head}>New giving</th>
            <th className={head}>New due</th>
            <th className={cn(head, "text-right")}>Rate %</th>
            <th className={cn(head, "text-right")}>Comm %</th>
            <th className={head}>Period</th>
            <th className={head}>Unit</th>
            <th className={head}>TDS</th>
            <th className={cn(head, "text-right")}>Interest</th>
            <th className={cn(head, "text-right")}>Commission</th>
            <th className={cn(head, "text-right")}>TDS Amt</th>
            <th className={cn(head, "text-right")}>CHQ Amt</th>
          </tr>
        </thead>
        <tbody>
          {records.map((r) => {
            const d = draft?.[r.id!];
            const v = viewOf(r, d);
            const was = r.changed_from;
            const days = d ? periodOf(d.period) : null;
            return (
              <tr
                key={r.id ?? r.reference_id}
                className="border-t border-border align-top"
                data-record={r.reference_id}
              >
                <td className={cell}>{r.reference_id}</td>
                <td className={cell}>{r.borrower_name}</td>
                <td className={cell}>{r.depositor_name}</td>
                <td className={num}>{showMoney(r.amount)}</td>
                <td className={cell}>{formatDate(r.giving_date)}</td>
                <td className={cell}>{formatDate(r.due_date)}</td>
                <td className={cell}>{formatDate(v.newGiving)}</td>
                <td className={cell}>
                  {was && !d && was.post_extension_due_date !== v.newDue ? (
                    <span>
                      {formatDate(was.post_extension_due_date)} → {formatDate(v.newDue)}
                    </span>
                  ) : (
                    formatDate(v.newDue)
                  )}
                </td>
                <td className={num}>{r.interest_rate}</td>
                <td className={num}>{v.commissionRate}</td>
                {d && onRow ? (
                  <>
                    <td className={cell}>
                      <Input
                        type="number"
                        min={0}
                        max={999}
                        step={1}
                        className="h-8 w-20"
                        aria-label={`Period for ${r.reference_id}`}
                        value={d.period}
                        onChange={(e) => onRow(r.id!, { ...d, period: e.target.value })}
                      />
                      {days === 0 ? (
                        <p className="mt-1 text-xs text-muted-foreground">
                          <span>Same day</span>
                          <br />
                          <span>no new interest or commission</span>
                        </p>
                      ) : null}
                      {d.unit === "days" && days !== null && days > 30 ? (
                        <p className="mt-1 text-xs text-muted-foreground">more than a month: check the unit?</p>
                      ) : null}
                    </td>
                    <td className={cell}>
                      <Select
                        className="h-8 w-24"
                        aria-label={`Unit for ${r.reference_id}`}
                        value={d.unit}
                        onChange={(e) => onRow(r.id!, { ...d, unit: e.target.value as ReportUnit })}
                      >
                        <option value="months">months</option>
                        <option value="days">days</option>
                      </Select>
                    </td>
                    <td className={cell}>
                      <label className="flex items-center gap-2">
                        <input
                          type="checkbox"
                          aria-label={`TDS for ${r.reference_id}`}
                          checked={d.tds}
                          onChange={(e) => onRow(r.id!, setTds(d, e.target.checked))}
                        />
                      </label>
                    </td>
                  </>
                ) : (
                  <>
                    <td className={cell}>
                      {was && (was.extension_period !== v.period || was.extension_period_unit !== v.unit) ? (
                        <span>
                          {periodText(was.extension_period, was.extension_period_unit)} → {periodText(v.period, v.unit)}
                        </span>
                      ) : (
                        periodText(v.period, v.unit)
                      )}
                      {v.period === 0 ? (
                        <p className="mt-1 text-xs text-muted-foreground">no new interest or commission</p>
                      ) : null}
                    </td>
                    <td className={cell}>{v.period === 0 ? "" : v.unit}</td>
                    <td className={cell}>
                      {was && was.tds_flag !== v.tds
                        ? `${was.tds_flag ? "Yes" : "No"} → ${v.tds ? "Yes" : "No"}`
                        : v.tds
                          ? "Yes"
                          : "No"}
                    </td>
                  </>
                )}
                <td className={num}>{showMoney(v.interest)}</td>
                <td className={num}>{showMoney(v.commission)}</td>
                <td className={num}>{showMoney(v.tdsAmount)}</td>
                <td className={num}>{showMoney(v.cheque)}</td>
              </tr>
            );
          })}
        </tbody>
        <tfoot>
          <tr className="border-t-2 border-border bg-muted font-medium" data-testid="totals-row">
            <td className={cell} colSpan={3}>
              Totals
            </td>
            <td className={num}>{showMoney(totals.amount)}</td>
            <td colSpan={9} />
            <td className={num}>{showMoney(totals.interest)}</td>
            <td className={num}>{showMoney(totals.commission)}</td>
            <td className={num}>{showMoney(totals.tds)}</td>
            <td className={num}>{showMoney(totals.cheque)}</td>
          </tr>
        </tfoot>
      </table>
    </div>
  );
}
