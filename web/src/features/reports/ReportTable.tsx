// A report's table on screen (Q105 to Q107): one short list of columns, grouped by borrower. Each
// borrower is a section with a header (the name and its Total Interest Rate), its rows, and a subtotal;
// a grand total ends the table. The columns are Depositor, Amount, Date (the new giving date), New Due Date, Period,
// Interest Amount, Commission Amount, CHQ Amount and TDS Amount. The Ref ID stays in the labels and the
// `data-record` attribute. It sits in its own box that scrolls sideways, so a phone keeps the whole
// width. With a draft (Modify) the Period cell is the number box and the months/days picker, three more
// cells open (Annual Interest Rate, the Commission rate that follows it, and TDS), and each changed row
// shows its new figures. Outside Modify a row whose rates moved shows old -> new under the Interest and
// Commission amounts (Q131), as a TDS change does under TDS Amount.
import type { ReportRow, ReportUnit } from "@/api/types";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { addToDate } from "@/lib/dates";
import { formatRate, parseRate, showMoney, type Totals } from "@/lib/money";
import { cn, formatDate } from "@/lib/utils";
import { commissionText, isChanged, periodOf, type Draft, type RowDraft } from "./modifyDraft";
import { groupBorrowers, periodShort, rateTotalLabel, totalsOfRows, type Figures, type Section } from "./sections";
import type { Preview } from "./useRowPreviews";

/** What a row said before its first Modify (Q70), or null when it was never changed. */
export function originalOf(
  record: ReportRow,
): { period: number; unit: ReportUnit; tds: boolean; newDue: string | null } | null {
  if (record.original_period == null) return null;
  const unit = record.original_unit ?? record.extension_period_unit;
  const period = record.original_period;
  const base = record.due_date;
  return {
    period,
    unit,
    tds: record.original_tds ?? record.tds_flag,
    newDue: base ? (period === 0 ? base : addToDate(base, period, unit)) : null,
  };
}

/**
 * The rate pair a row was made with (Q131, migration 0012) when a Modify moved it, as plain rates
 * ("12", "6"); null when the pair is unchanged, or when the server sends no originals.
 */
export function rateWasOf(
  record: Pick<ReportRow, "interest_rate" | "commission_rate" | "original_interest_rate" | "original_commission_rate">,
): { interest: string; commission: string } | null {
  const wasInterest = parseRate(record.original_interest_rate ?? "");
  const wasCommission = parseRate(record.original_commission_rate ?? "");
  const nowInterest = parseRate(record.interest_rate);
  const nowCommission = parseRate(record.commission_rate);
  if (wasInterest === null || wasCommission === null || nowInterest === null || nowCommission === null) return null;
  if (wasInterest === nowInterest && wasCommission === nowCommission) return null;
  return { interest: formatRate(wasInterest), commission: formatRate(wasCommission) };
}

/** What a row shows now: the saved values, or the draft's new ones while Modify is open. */
export interface RowView {
  period: number;
  unit: ReportUnit;
  tds: boolean;
  interest: string | null;
  commission: string | null;
  tdsAmount: string | null;
  cheque: string | null;
  newGiving: string | null;
  newDue: string | null;
  /** The server has not answered for this draft row yet (or could not). */
  pending: "loading" | "failed" | null;
}

export function viewOf(record: ReportRow, row?: RowDraft, preview?: Preview): RowView {
  if (row && isChanged(record, row)) {
    const ready = preview?.state === "ready" ? preview.result : null;
    return {
      period: periodOf(row.period) ?? record.extension_period,
      unit: row.unit,
      tds: row.tds,
      interest: ready?.interest ?? null,
      commission: ready?.commission ?? null,
      tdsAmount: ready?.tds ?? null,
      cheque: ready?.cheque ?? null,
      newGiving: ready?.newGiving ?? null,
      newDue: ready?.newDue ?? null,
      pending: ready ? null : preview?.state === "failed" ? "failed" : "loading",
    };
  }
  return {
    period: record.extension_period,
    unit: record.extension_period_unit,
    tds: record.tds_flag,
    interest: record.interest_amount,
    commission: record.commission_amount,
    tdsAmount: record.tds_amount,
    cheque: record.chq_amount,
    newGiving: record.post_extension_giving_date,
    newDue: record.post_extension_due_date,
    pending: null,
  };
}

/** The figures a row adds to a subtotal: the draft's new ones for a changed row. */
export function figuresFor(draft?: Draft | null, previews?: Record<number, Preview>) {
  return (r: ReportRow): Figures => {
    const v = viewOf(r, draft?.[r.id!], previews?.[r.id!]);
    return { amount: r.amount, interest: v.interest, commission: v.commission, tds: v.tdsAmount, cheque: v.cheque };
  };
}

/** The grand total of a report's rows (draft figures included). */
export const totalsFor = (records: ReportRow[], draft?: Draft | null, previews?: Record<number, Preview>): Totals =>
  totalsOfRows(records, figuresFor(draft, previews));

const head = "whitespace-nowrap p-2 font-medium";
const cell = "whitespace-nowrap p-2";
const num = "whitespace-nowrap p-2 text-right";

export function ReportTable(props: {
  records: ReportRow[];
  draft?: Draft | null;
  onRow?: (id: number, row: RowDraft) => void;
  /** The server's figures for each changed draft row. */
  previews?: Record<number, Preview>;
  /** An accessible name for the scroll box. */
  label?: string;
}) {
  const { records, draft, onRow, previews } = props;
  const modify = Boolean(draft && onRow);
  const sections = groupBorrowers(records);
  const figures = figuresFor(draft, previews);
  // A changed row counts as waiting until the server's figures for it are ready. That includes a row
  // with no preview at all (a half-typed period, a rate above the total: none is asked for), so a
  // subtotal never shows a sum with that row's figures missing (review S2).
  const waitingIn = (rows: ReportRow[]) =>
    rows.some((r) => {
      const d = draft?.[r.id!];
      return d && isChanged(r, d) ? previews?.[r.id!]?.state !== "ready" : false;
    });
  const shown = (text: string, waiting: boolean) => (waiting ? "…" : showMoney(text));
  const grand = totalsOfRows(records, figures);
  const grandWaiting = waitingIn(records);
  // Columns before the first money column: Depositor, Amount, New Giving, New Due, Period (+ the two rates and TDS in Modify).
  const lead = modify ? 8 : 5;
  const width = lead + 4;
  return (
    <div
      className="min-h-0 flex-1 overflow-auto rounded-md border border-border"
      role="region"
      aria-label={props.label ?? "Report rows"}
      tabIndex={0}
      data-testid="report-scroll"
    >
      <table className={cn("w-full text-left text-sm", modify ? "min-w-[1500px]" : "min-w-[960px]")}>
        <thead className="sticky top-0 z-10 bg-muted text-xs text-muted-foreground">
          <tr>
            <th className={head}>Depositor</th>
            <th className={cn(head, "text-right")}>Amount</th>
            <th className={head}>Date</th>
            <th className={head}>New Due Date</th>
            <th className={head}>Period</th>
            {modify ? (
              <>
                <th className={cn(head, "text-right")}>Annual Interest Rate (%)</th>
                <th className={cn(head, "text-right")}>Annual Commission Rate (%)</th>
                <th className={head}>TDS</th>
              </>
            ) : null}
            <th className={cn(head, "text-right")}>Interest Amount</th>
            <th className={cn(head, "text-right")}>Commission Amount</th>
            <th className={cn(head, "text-right")}>CHQ Amount</th>
            <th className={cn(head, "text-right")}>TDS Amount</th>
          </tr>
        </thead>
        {sections.map((section) => (
          <SectionBody
            key={section.key}
            section={section}
            draft={draft}
            onRow={onRow}
            previews={previews}
            figures={figures}
            lead={lead}
            width={width}
            shown={shown}
            waiting={waitingIn(section.rows)}
          />
        ))}
        <tbody>
          <tr className="border-t-2 border-border bg-muted font-medium" data-testid="totals-row">
            <td className={cell}>Grand total</td>
            <td className={num}>{showMoney(grand.amount)}</td>
            <td colSpan={lead - 2} />
            <td className={num}>{shown(grand.interest, grandWaiting)}</td>
            <td className={num}>{shown(grand.commission, grandWaiting)}</td>
            <td className={num}>{shown(grand.cheque, grandWaiting)}</td>
            <td className={num}>{shown(grand.tds, grandWaiting)}</td>
          </tr>
        </tbody>
      </table>
    </div>
  );
}

function SectionBody(props: {
  section: Section;
  draft?: Draft | null;
  onRow?: (id: number, row: RowDraft) => void;
  previews?: Record<number, Preview>;
  figures: (r: ReportRow) => Figures;
  lead: number;
  width: number;
  shown: (text: string, waiting: boolean) => string;
  waiting: boolean;
}) {
  const { section, draft, onRow, previews, figures, lead, width, shown, waiting } = props;
  const subtotal = totalsOfRows(section.rows, figures);
  return (
    <tbody data-section={section.key}>
      <tr className="border-t-2 border-border bg-muted/50" data-testid="section-header">
        <th colSpan={width} scope="colgroup" className="whitespace-nowrap p-2 text-left font-semibold">
          <span>{section.name}</span>
          <span className="ml-3 font-normal text-muted-foreground">{rateTotalLabel(section)}</span>
        </th>
      </tr>
      {section.rows.map((r) => {
        const d = draft?.[r.id!];
        const v = viewOf(r, d, previews?.[r.id!]);
        const was = originalOf(r);
        const wait = v.pending === "loading" ? "…" : v.pending === "failed" ? "n/a" : null;
        const days = d ? periodOf(d.period) : null;
        const editing = d && onRow ? d : null;
        // old -> new rates, under their amounts like TDS's; the rate inputs take over in Modify
        const rateWas = editing ? null : rateWasOf(r);
        return (
          <tr key={r.id ?? r.reference_id} className="border-t border-border align-top" data-record={r.reference_id}>
            <td className={cell}>{r.depositor_name}</td>
            <td className={num}>{showMoney(r.amount)}</td>
            <td className={cell}>{wait ?? formatDate(v.newGiving)}</td>
            <td className={cell}>
              {wait ??
                (was && !d && was.newDue !== v.newDue ? (
                  <span>
                    {formatDate(was.newDue)} → {formatDate(v.newDue)}
                  </span>
                ) : (
                  formatDate(v.newDue)
                ))}
            </td>
            {editing ? (
              <>
                <td className={cell}>
                  <div className="flex items-center gap-2">
                    <Input
                      type="number"
                      min={0}
                      max={999}
                      step={1}
                      className="h-8 w-20"
                      aria-label={`Period for ${r.reference_id}`}
                      value={editing.period}
                      onChange={(e) => onRow!(r.id!, { ...editing, period: e.target.value })}
                    />
                    <Select
                      className="h-8 w-24"
                      aria-label={`Unit for ${r.reference_id}`}
                      value={editing.unit}
                      onChange={(e) => onRow!(r.id!, { ...editing, unit: e.target.value as ReportUnit })}
                    >
                      <option value="months">months</option>
                      <option value="days">days</option>
                    </Select>
                  </div>
                  {days === 0 ? (
                    <p className="mt-1 text-xs text-muted-foreground">
                      <span>Same day</span>
                      <br />
                      <span>no new interest or commission</span>
                    </p>
                  ) : null}
                  {editing.unit === "days" && days !== null && days > 30 ? (
                    <p className="mt-1 text-xs text-muted-foreground">more than a month: check the unit?</p>
                  ) : null}
                </td>
                <td className={num}>
                  <Input
                    type="number"
                    min={0}
                    step="any"
                    className="ml-auto h-8 w-24 text-right"
                    aria-label={`Annual Interest Rate (%) for ${r.reference_id}`}
                    value={editing.interest}
                    onChange={(e) => onRow!(r.id!, { ...editing, interest: e.target.value })}
                  />
                </td>
                <td className={num} aria-label={`Annual Commission Rate (%) for ${r.reference_id}`}>
                  {commissionText(r, editing) ?? "-"}
                </td>
                <td className={cell}>
                  <label className="flex items-center gap-2">
                    <input
                      type="checkbox"
                      aria-label={`TDS for ${r.reference_id}`}
                      checked={editing.tds}
                      onChange={(e) => onRow!(r.id!, { ...editing, tds: e.target.checked })}
                    />
                  </label>
                </td>
              </>
            ) : (
              <td className={cell}>
                {was && (was.period !== v.period || was.unit !== v.unit) ? (
                  <span>
                    {periodShort(was.period, was.unit)} → {periodShort(v.period, v.unit)}
                  </span>
                ) : (
                  periodShort(v.period, v.unit)
                )}
                {v.period === 0 ? (
                  <p className="mt-1 text-xs text-muted-foreground">no new interest or commission</p>
                ) : null}
              </td>
            )}
            <td className={num}>
              {wait ?? showMoney(v.interest)}
              {rateWas ? (
                <p className="mt-1 text-xs text-muted-foreground">
                  Interest rate {rateWas.interest}% → {formatRate(parseRate(r.interest_rate)!)}%
                </p>
              ) : null}
            </td>
            <td className={num}>
              {wait ?? showMoney(v.commission)}
              {rateWas ? (
                <p className="mt-1 text-xs text-muted-foreground">
                  Commission rate {rateWas.commission}% → {formatRate(parseRate(r.commission_rate)!)}%
                </p>
              ) : null}
            </td>
            <td className={num}>{wait ?? showMoney(v.cheque)}</td>
            <td className={num}>
              {wait ?? showMoney(v.tdsAmount)}
              {was && was.tds !== v.tds && !editing ? (
                <p className="mt-1 text-xs text-muted-foreground">
                  TDS {was.tds ? "Yes" : "No"} → {v.tds ? "Yes" : "No"}
                </p>
              ) : null}
            </td>
          </tr>
        );
      })}
      <tr className="border-t border-border bg-muted/30 font-medium" data-testid="subtotal-row">
        <td className={cell}>Subtotal</td>
        <td className={num}>{showMoney(subtotal.amount)}</td>
        <td colSpan={lead - 2} />
        <td className={num}>{shown(subtotal.interest, waiting)}</td>
        <td className={num}>{shown(subtotal.commission, waiting)}</td>
        <td className={num}>{shown(subtotal.cheque, waiting)}</td>
        <td className={num}>{shown(subtotal.tds, waiting)}</td>
      </tr>
    </tbody>
  );
}
