// A report's table on screen (Q105 to Q107, Q191): grouped by borrower. Each borrower is a section
// with a heading (the name), its rows and a Total; a Grand Total ends the
// table. The nine columns and their labels come from `reportColumns.tsx`, one definition shared with the
// print sheet: Amount, Depositor, Date (the new giving date), Period, New_Due, Interest, TDS, CHQ and
// Commission. The Ref ID stays in the labels and the `data-record` attribute. It sits in its own box that
// scrolls sideways, so a phone keeps the whole width. With a draft (Modify) the Period cell is the number
// box and the months/days picker, and three more cells open (Annual Interest Rate, the Commission rate
// that follows it, and Apply TDS), and each changed row shows its new figures. Outside Modify a row
// whose rates moved shows old -> new under the Interest and Commission amounts (Q131), as a TDS change
// does under TDS.
import { Fragment } from "react";
import type { ReportList, ReportRow, ReportUnit } from "@/api/types";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { addToDate } from "@/lib/dates";
import { formatRate, parseRate, type Totals } from "@/lib/money";
import { cn, formatDate } from "@/lib/utils";
import { commissionText, isChanged, periodOf, type Draft, type RowDraft } from "./modifyDraft";
import {
  BORROWER_HEADING_BOX,
  BORROWER_NAME_STYLE,
  dateOrDash,
  GRAND_TOTAL_LABEL,
  GrandTotalSpacer,
  NUM_CELL as num,
  columnsOf,
  movesDueDates,
  moneyOf,
  totalFigures,
  ReportColGroup,
  TEXT_CELL as cell,
  TOTAL_LABEL,
  TotalRow,
} from "./reportColumns";
import { groupBorrowers, periodShort, reportRateLine, totalsOfRows, type Figures, type Section } from "./sections";
import type { Preview } from "./useRowPreviews";
import { DepositMath } from "./DepositMath";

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

/** The new due date of a row that has one, for a draft's period. */
function movedDue(record: ReportRow, row: RowDraft): string | null {
  const period = periodOf(row.period);
  if (!record.post_extension_due_date || !record.due_date || period === null) return null;
  return period === 0 ? record.due_date : addToDate(record.due_date, period, row.unit);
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
  balance: string | null;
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
      balance: ready?.balance ?? null,
      newGiving: ready?.newGiving ?? null,
      // The server's deposits sums carry no dates: an extension's row works its own out.
      newDue: ready ? (ready.newDue ?? movedDue(record, row)) : null,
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
    balance: record.balance_amount ?? null,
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

const head = "px-1 py-1 font-medium";

export function ReportTable(props: {
  records: ReportRow[];
  /** Which list the rows come from: it decides the columns and whether figures are whole rupees. */
  list?: ReportList;
  draft?: Draft | null;
  onRow?: (id: number, row: RowDraft) => void;
  /** The server's figures for each changed draft row. */
  previews?: Record<number, Preview>;
  /** An accessible name for the scroll box. */
  label?: string;
}) {
  const { records, draft, onRow, previews, list = "securities" } = props;
  const moves = movesDueDates(records);
  const columns = columnsOf(list, moves);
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
  const totals = (t: Totals, waiting: boolean) => totalFigures(list, t).map((figure) => (waiting ? "…" : figure));
  const grand = totalsOfRows(records, figures);
  const grandWaiting = waitingIn(records);
  // Columns before Interest: Amount, Depositor and the dates and period (+ the two rates and TDS in Modify).
  const lead = columns.findIndex((c) => c.key === "interest") + (modify ? 3 : 0);
  const width = columns.length + (modify ? 3 : 0);
  return (
    <div
      className="min-h-0 flex-1 overflow-auto rounded-md border border-border"
      role="region"
      aria-label={props.label ?? "Report rows"}
      tabIndex={0}
      data-testid="report-scroll"
    >
      <p className="px-1 py-1 text-sm font-medium" data-testid="report-rate">
        {reportRateLine(records, list)}
      </p>
      <table className={cn("w-full text-left text-sm", modify ? "min-w-[1500px]" : "table-fixed min-w-[980px]")}>
        {modify ? null : <ReportColGroup list={list} moves={moves} />}
        <thead className="sticky top-0 z-10 bg-muted text-xs text-muted-foreground">
          <tr>
            {columns.map((c) => (
              <Fragment key={c.key}>
                <th className={cn(head, c.numeric && "text-right")}>{c.label}</th>
                {modify && c.key === "period" ? (
                  <>
                    <th className={cn(head, "text-right")}>Annual Interest Rate (%)</th>
                    <th className={cn(head, "text-right")}>Annual Commission Rate (%)</th>
                    <th className={head}>Apply TDS</th>
                  </>
                ) : null}
              </Fragment>
            ))}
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
            list={list}
            moves={moves}
            lead={lead}
            width={width}
            totals={totals}
            waiting={waitingIn(section.rows)}
          />
        ))}
        <tbody>
          <GrandTotalSpacer columns={width} />
          <TotalRow
            label={GRAND_TOTAL_LABEL}
            amount={moneyOf(list)(grand.amount)}
            figures={totals(grand, grandWaiting)}
            blank={lead - 2}
            testId="totals-row"
            className="border-t-2 border-border bg-muted"
          />
        </tbody>
      </table>
      {list === "deposits" && !modify ? <DepositMath records={records} /> : null}
    </div>
  );
}

function SectionBody(props: {
  section: Section;
  draft?: Draft | null;
  onRow?: (id: number, row: RowDraft) => void;
  previews?: Record<number, Preview>;
  figures: (r: ReportRow) => Figures;
  list: ReportList;
  moves: boolean;
  lead: number;
  width: number;
  totals: (t: Totals, waiting: boolean) => string[];
  waiting: boolean;
}) {
  const { section, draft, onRow, previews, figures, list, moves, lead, width, totals, waiting } = props;
  const showMoney = moneyOf(list);
  const deposits = list === "deposits";
  const subtotal = totalsOfRows(section.rows, figures);
  return (
    <tbody data-section={section.key}>
      <tr className="border-t-2 border-border" data-testid="section-header">
        <th colSpan={width} scope="colgroup" className={BORROWER_HEADING_BOX} data-testid="borrower-heading">
          <span className={BORROWER_NAME_STYLE}>{section.name}</span>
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
            <td className={num}>{showMoney(r.amount)}</td>
            <td className={cell}>{r.depositor_name}</td>
            <td className={cell}>
              {deposits ? dateOrDash(formatDate(r.due_date)) : (wait ?? dateOrDash(formatDate(v.newGiving)))}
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
                  {!deposits && editing.unit === "days" && days !== null && days > 30 ? (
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
                {editing.commission !== undefined ? (
                  <td className={num}>
                    <Input
                      type="number"
                      min={0}
                      max={100}
                      step="any"
                      className="ml-auto h-8 w-24 text-right"
                      aria-label={`Annual Commission Rate (%) for ${r.reference_id}`}
                      value={editing.commission}
                      onChange={(e) => onRow!(r.id!, { ...editing, commission: e.target.value })}
                    />
                  </td>
                ) : (
                  <td className={num} aria-label={`Annual Commission Rate (%) for ${r.reference_id}`}>
                    {commissionText(r, editing) ?? "-"}
                  </td>
                )}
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
                  periodShort(v.period, v.unit, r.paidoff_date != null)
                )}
                {v.period === 0 ? (
                  <p className="mt-1 text-xs text-muted-foreground">no new interest or commission</p>
                ) : null}
              </td>
            )}
            {deposits && !moves ? null : (
              <td className={cell}>
                {wait ??
                  (was && !d && was.newDue !== v.newDue ? (
                    <span>
                      {dateOrDash(formatDate(was.newDue))} → {dateOrDash(formatDate(v.newDue))}
                    </span>
                  ) : (
                    dateOrDash(formatDate(v.newDue))
                  ))}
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
              {wait ?? showMoney(v.tdsAmount)}
              {was && was.tds !== v.tds && !editing ? (
                <p className="mt-1 text-xs text-muted-foreground">
                  TDS {was.tds ? "Yes" : "No"} → {v.tds ? "Yes" : "No"}
                </p>
              ) : null}
            </td>
            <td className={num}>{wait ?? showMoney(v.cheque)}</td>
            <td className={num}>
              {wait ?? showMoney(v.commission)}
              {rateWas ? (
                <p className="mt-1 text-xs text-muted-foreground">
                  Commission rate {rateWas.commission}% → {formatRate(parseRate(r.commission_rate)!)}%
                </p>
              ) : null}
            </td>
            {deposits ? <td className={num}>{wait ?? showMoney(v.balance)}</td> : null}
          </tr>
        );
      })}
      <TotalRow
        label={TOTAL_LABEL}
        amount={showMoney(subtotal.amount)}
        figures={totals(subtotal, waiting)}
        blank={lead - 2}
        testId="subtotal-row"
        className="border-t border-border bg-muted/30"
      />
    </tbody>
  );
}
