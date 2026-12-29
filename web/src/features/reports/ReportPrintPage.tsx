// The print view (Q190, Q191): an A4 portrait "Interest Report <id>" in the client's layout, for a report in
// any status. It is a React route (`/reports/<id>/print`, see lib/route.ts), printed with the browser's
// own print. Every value is a React text node: nothing here writes HTML.
//   - The title, then the report's one total rate, then one block per borrower (the borrower's
//     name, centred on a highlight above that borrower's table), then a footer once: Mode, Modified, Status.
//   - Each borrower's table ends with a Total row and the last table with the Grand Total (Q190a, Q191).
//   - Nothing else is on the sheet: no pending banner, no expiry date, no notes. The desktop's print and the on-screen tables are unchanged.
//   - Each borrower after the first starts a new page (Q108); the column headers repeat when a table
//     runs onto another page, and the borrower's heading stays with its table (index.css).
// Page numbers are an `@page` margin box (index.css): Chromium draws them, and a browser that does
// not support margin boxes prints with its own page numbers.
import { ArrowLeft, Printer } from "lucide-react";
import { useState } from "react";
import type { ReportDetail, ReportList, ReportRow } from "@/api/types";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { useApproval } from "@/features/approvals/useApprovals";
import { leavePrint } from "@/lib/route";
import { cn, formatDate, formatWhenIst } from "@/lib/utils";
import {
  BORROWER_HEADING_BOX,
  BORROWER_NAME_STYLE,
  GRAND_TOTAL_LABEL,
  GrandTotalSpacer,
  REPORT_LABELS,
  type ReportColumnKey,
  ReportColGroup,
  TEXT_CELL,
  NUM_CELL,
  TOTAL_LABEL,
  TotalRow,
  cellClass,
  columnsOf,
  movesDueDates,
  dateOrDash,
  moneyOf,
  totalFigures,
} from "./reportColumns";
import { groupBorrowers, periodShort, reportRateLine, totalsOfRows } from "./sections";

const STATUS_TEXT = { pending: "Pending", approved: "Approved", rejected: "Rejected", reverted: "Reverted" } as const;

/** The column labels, in order: one shared definition with the screen table (Q191). */
export const PRINT_COLUMNS = REPORT_LABELS;

const capitalised = (word: string) => word.charAt(0).toUpperCase() + word.slice(1);

/** `Total Annual Interest rate = 15%`, as the rows hold it; a deposits report has two rates and shows both. */
export function totalRateLine(report: ReportDetail): string {
  return reportRateLine(report.records, report.list_name);
}

/** The report's mode label on paper: Monthly, Daily, Both or Paid-off. */
export const modeLabel = (mode: ReportDetail["mode"]): string => (mode === "Paidoff" ? "Paid-off" : mode);

/** `17 Dec 2026, 14:05 · Bookkeeper` (India's clock and the role, never an email or an id, Q98), or `Not modified`. */
export function modifiedLine(report: ReportDetail): string {
  if (!report.modified_at) return "Not modified";
  const when = formatWhenIst(report.modified_at);
  return report.modified_by_role ? `${when} · ${capitalised(report.modified_by_role)}` : when;
}

function printCell(r: ReportRow, key: ReportColumnKey, list: ReportList): string {
  const money = moneyOf(list);
  switch (key) {
    case "amount":
      return money(r.amount);
    case "depositor":
      return r.depositor_name;
    case "date":
      return dateOrDash(formatDate(r.post_extension_giving_date));
    case "period":
      return periodShort(r.extension_period, r.extension_period_unit, r.paidoff_date != null);
    case "newDue":
      return dateOrDash(formatDate(r.post_extension_due_date));
    case "interest":
      return money(r.interest_amount);
    case "tds":
      return money(r.tds_amount);
    case "cheque":
      return money(r.chq_amount);
    case "commission":
      return money(r.commission_amount);
    case "due":
      return dateOrDash(formatDate(r.due_date));
    case "balance":
      return money(r.balance_amount);
  }
}

function PrintTotal(props: {
  label: string;
  rows: ReportRow[];
  list: ReportList;
  moves: boolean;
  balance: boolean;
  testId: string;
  className: string;
}) {
  const t = totalsOfRows(props.rows);
  return (
    <TotalRow
      label={props.label}
      amount={moneyOf(props.list)(t.amount)}
      figures={totalFigures(props.list, t, props.balance)}
      // The columns between the Depositor and Interest.
      blank={columnsOf(props.list, props.moves).findIndex((c) => c.key === "interest") - 2}
      testId={props.testId}
      className={props.className}
    />
  );
}

export function ReportSheet({ report, balance = true }: { report: ReportDetail; balance?: boolean }) {
  const sections = groupBorrowers(report.records);
  const list = report.list_name;
  const moves = movesDueDates(report.records); // of the report, so every borrower's table lines up
  const columns = columnsOf(list, moves, balance);
  return (
    <article
      aria-label={list === "deposits" ? "Deposits interest report" : "Security interest report"}
      className="print-sheet mx-auto my-4 w-full max-w-[794px] bg-white p-6 text-black shadow-sm"
    >
      <h1 className="text-lg font-semibold">
        {list === "deposits" ? "Deposits Interest Report" : "Interest Report"} {report.report_id}
      </h1>
      <p className="mt-1 text-sm" data-testid="report-rate">
        {totalRateLine(report)}
      </p>
      {sections.map((section, i) => (
        <section key={section.key} className="print-section mt-4" data-section={section.key}>
          <h2 className={`print-borrower mb-1 text-sm ${BORROWER_HEADING_BOX}`} data-testid="print-borrower">
            <span className={BORROWER_NAME_STYLE}>{section.name}</span>
          </h2>
          <div className="overflow-x-auto print:overflow-visible">
            <table className="w-full min-w-[46rem] table-fixed border-collapse text-left print:min-w-0">
              <ReportColGroup list={list} moves={moves} balance={balance} />
              <thead>
                <tr className="border-y border-black">
                  {columns.map((c) => (
                    <th key={c.key} className={`${c.numeric ? NUM_CELL : TEXT_CELL} font-semibold`}>
                      {c.label}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {section.rows.map((r) => (
                  <tr key={r.id ?? r.reference_id} className="border-b border-gray-300" data-record={r.reference_id}>
                    {columns.map((c) => (
                      <td key={c.key} className={cn(cellClass(c), c.key === "depositor" && "person-name")}>
                        {printCell(r, c.key, list)}
                      </td>
                    ))}
                  </tr>
                ))}
                <PrintTotal
                  label={TOTAL_LABEL}
                  rows={section.rows}
                  list={list}
                  moves={moves}
                  balance={balance}
                  testId="subtotal-row"
                  className="border-t border-black"
                />
              </tbody>
              {/* A tbody, not a tfoot: a table footer would repeat on every printed page. */}
              {i === sections.length - 1 ? (
                <tbody className="print-grand-total">
                  <GrandTotalSpacer columns={columns.length} />
                  <PrintTotal
                    label={GRAND_TOTAL_LABEL}
                    rows={report.records}
                    list={list}
                    moves={moves}
                    balance={balance}
                    testId="totals-row"
                    className="border-t-2 border-black"
                  />
                </tbody>
              ) : null}
            </table>
          </div>
        </section>
      ))}
      <footer className="print-reference mt-6 text-sm" data-testid="report-reference">
        <dl className="flex flex-wrap gap-x-8 gap-y-1">
          <div>
            <dt className="inline font-semibold">Mode</dt> = <dd className="inline">{modeLabel(report.mode)}</dd>
          </div>
          <div>
            <dt className="inline font-semibold">Modified</dt> = <dd className="inline">{modifiedLine(report)}</dd>
          </div>
          <div>
            <dt className="inline font-semibold">Status</dt> = <dd className="inline">{STATUS_TEXT[report.status]}</dd>
          </div>
        </dl>
      </footer>
    </article>
  );
}

const BALANCE_CHOICES = [
  [true, "With Balance"],
  [false, "Without Balance"],
] as const;

/** With or without the Balance column, on a deposits report's paper only. */
function BalanceChoice(props: { value: boolean | null; onChange: (balance: boolean) => void }) {
  return (
    <div className="flex gap-1" role="group" aria-label="Balance column">
      {BALANCE_CHOICES.map(([choice, label]) => (
        <Button
          key={label}
          size="sm"
          variant={props.value === choice ? "default" : "outline"}
          aria-pressed={props.value === choice}
          onClick={() => props.onChange(choice)}
        >
          {label}
        </Button>
      ))}
    </div>
  );
}

export function ReportPrintPage({ reportId }: { reportId: string }) {
  const { data: report, isPending, isError } = useApproval(reportId);
  // A deposits report is asked about first: nothing is drawn (or can be printed) before the answer.
  const [balance, setBalance] = useState<boolean | null>(null);
  const deposits = report?.list_name === "deposits";
  const asking = deposits && balance === null;
  const [note, setNote] = useState<string | null>(null);

  function print() {
    try {
      window.print();
    } catch {
      setNote("Printing was blocked here, so nothing was sent to a printer.");
    }
  }

  return (
    <div className="print-page h-full overflow-auto bg-muted" data-testid="print-page">
      <div className="no-print sticky top-0 z-10 flex flex-wrap items-center gap-3 border-b border-border bg-background px-4 py-2">
        <Button variant="outline" size="sm" onClick={leavePrint}>
          <ArrowLeft /> Back
        </Button>
        <Button size="sm" onClick={print} disabled={!report || asking}>
          <Printer /> Print
        </Button>
        {deposits && balance !== null ? <BalanceChoice value={balance} onChange={setBalance} /> : null}
        {note ? (
          <span role="status" className="text-xs text-destructive">
            {note}
          </span>
        ) : null}
      </div>
      {isPending ? <p className="p-6 text-sm text-muted-foreground">Loading the report…</p> : null}
      {isError ? (
        <p role="alert" className="p-6 text-sm text-destructive">
          This report could not be loaded.
        </p>
      ) : null}
      {report && !asking ? <ReportSheet report={report} balance={balance ?? true} /> : null}
      <Dialog
        open={asking}
        onOpenChange={(open) => (open ? undefined : leavePrint())}
        title="Print the Balance column?"
        description="You can change this on the next page, before you print."
      >
        <BalanceChoice value={null} onChange={setBalance} />
      </Dialog>
    </div>
  );
}
