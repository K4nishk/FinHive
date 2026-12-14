// The print view (rules 15 and 16): an A4 landscape "Loan interest report" in the desktop's layout,
// for a report in any status. It is a React route (`/reports/<id>/print`, see lib/route.ts), printed
// with the browser's own print. Every value is a React text node: nothing here writes HTML.
//   - The columns are the screen's (Q105); the rows are in one section per borrower (Q107), each section
//     after the first on a new page (Q108) with the column headers repeated if it runs on, then a grand
//     total, then the reference block once in small text (Q109).
//   - A pending report says "Pending approval: not final" at the top of every page (Q110).
//   - A 0-day row reads "Same day" with its amount, no new interest or commission, and unchanged dates.
//   - A row changed after the report was made carries an asterisk and the footnote.
// Page numbers are an `@page` margin box (index.css): Chromium draws them, and a browser that does
// not support margin boxes prints with its own page numbers.
import { ArrowLeft, Printer } from "lucide-react";
import { useState } from "react";
import type { ReportDetail } from "@/api/types";
import { Button } from "@/components/ui/button";
import { MODE_LABEL } from "@/features/approvals/approvalFlow";
import { useApproval } from "@/features/approvals/useApprovals";
import { leavePrint } from "@/lib/route";
import { showMoney } from "@/lib/money";
import { formatDate, formatWhen } from "@/lib/utils";
import { groupBorrowers, periodShort, rateTotalLabel, totalsOfRows } from "./sections";

const STATUS_TEXT = { pending: "Pending", approved: "Approved", rejected: "Rejected", reverted: "Reverted" } as const;

/** A role and a time, as the header shows them. A role is a word, never an email or an id (Q98). */
const byAt = (role: string | null | undefined, at: string | null | undefined) =>
  [role, formatWhen(at, { year: true })].filter(Boolean).join(", ");

/** The three "who and when" lines of the header, from what the API sends (see INSIGHTS: no creator role, no decision time). */
export function headerLines(report: ReportDetail): { label: string; value: string }[] {
  const decided = report.status === "pending" ? null : STATUS_TEXT[report.status];
  return [
    {
      label: "Created",
      value: `${formatWhen(report.created_at, { year: true })} (${report.actor === "AGENT" ? "the agent" : "form"})`,
    },
    {
      label: "Last modified",
      value: report.modified_at ? byAt(report.modified_by_role, report.modified_at) : "Not modified",
    },
    {
      label: "Approved",
      value:
        report.status === "approved"
          ? byAt(report.decided_by_role, report.updated_at)
          : decided && report.status !== "pending"
            ? `Not approved (${decided.toLowerCase()}${report.decided_by_role ? ` by ${report.decided_by_role}` : ""})`
            : "Not approved",
    },
  ];
}

/**
 * "Pending approval: not final", ONE element. It sits in the table's header group, so the browser prints
 * it at the top of every page (Q110) with the column headers. Lane DEL adds the expiry date to this
 * component; keep it one element.
 */
export function PendingBanner() {
  return <p className="my-2 border border-black px-2 py-1 text-sm font-semibold">Pending approval: not final</p>;
}

const MONEY_HEADS = ["Interest Amount", "Commission Amount", "CHQ Amount", "TDS Amount"] as const;
const WIDTH = 9; // Depositor, Amount, New Giving Date, New Due Date, Period and the four money columns

export function ReportSheet({ report }: { report: ReportDetail }) {
  const sections = groupBorrowers(report.records);
  const grand = totalsOfRows(report.records);
  const modified = report.records.some((r) => r.original_period != null);
  return (
    <article
      aria-label="Loan interest report"
      className="print-sheet mx-auto my-4 w-full max-w-[1123px] bg-white p-6 text-xs text-black shadow-sm"
    >
      <h1 className="text-lg font-semibold">Loan interest report</h1>
      <table className="mt-2 w-full border-collapse text-left">
        <thead>
          {report.status === "pending" ? (
            <tr>
              <th colSpan={WIDTH} className="p-0 text-left font-normal">
                <PendingBanner />
              </th>
            </tr>
          ) : null}
          <tr className="border-y border-black">
            <th className="p-1 font-semibold">Depositor</th>
            <th className="p-1 text-right font-semibold">Amount</th>
            <th className="p-1 font-semibold">New Giving Date</th>
            <th className="p-1 font-semibold">New Due Date</th>
            <th className="p-1 font-semibold">Period</th>
            {MONEY_HEADS.map((h) => (
              <th key={h} className="p-1 text-right font-semibold">
                {h}
              </th>
            ))}
          </tr>
        </thead>
        {sections.map((section) => {
          const subtotal = totalsOfRows(section.rows);
          return (
            <tbody key={section.key} className="print-section" data-section={section.key}>
              <tr className="section-header" data-testid="section-header">
                <th colSpan={WIDTH} scope="colgroup" className="pb-1 pt-3 text-left text-sm font-semibold">
                  <span>{section.name}</span>
                  <span className="ml-3 font-normal">{rateTotalLabel(section)}</span>
                </th>
              </tr>
              {section.rows.map((r) => (
                <tr key={r.id ?? r.reference_id} className="border-b border-gray-300" data-record={r.reference_id}>
                  <td className="p-1">
                    {r.depositor_name}
                    {r.original_period != null ? <span aria-label="changed after the report was made">*</span> : null}
                  </td>
                  <td className="p-1 text-right">{showMoney(r.amount)}</td>
                  <td className="p-1">{formatDate(r.post_extension_giving_date)}</td>
                  <td className="p-1">{formatDate(r.post_extension_due_date)}</td>
                  <td className="p-1">{periodShort(r.extension_period, r.extension_period_unit)}</td>
                  <td className="p-1 text-right">{showMoney(r.interest_amount)}</td>
                  <td className="p-1 text-right">{showMoney(r.commission_amount)}</td>
                  <td className="p-1 text-right">{showMoney(r.chq_amount)}</td>
                  <td className="p-1 text-right">{showMoney(r.tds_amount)}</td>
                </tr>
              ))}
              <tr className="border-t border-black font-semibold" data-testid="subtotal-row">
                <td className="p-1">Subtotal</td>
                <td className="p-1 text-right">{showMoney(subtotal.amount)}</td>
                <td colSpan={3} />
                <td className="p-1 text-right">{showMoney(subtotal.interest)}</td>
                <td className="p-1 text-right">{showMoney(subtotal.commission)}</td>
                <td className="p-1 text-right">{showMoney(subtotal.cheque)}</td>
                <td className="p-1 text-right">{showMoney(subtotal.tds)}</td>
              </tr>
            </tbody>
          );
        })}
        {/* A tbody, not a tfoot: a table footer would repeat on every printed page. */}
        <tbody className="print-grand-total">
          <tr className="border-t-2 border-black font-semibold" data-testid="totals-row">
            <td className="p-1">Grand total</td>
            <td className="p-1 text-right">{showMoney(grand.amount)}</td>
            <td colSpan={3} />
            <td className="p-1 text-right">{showMoney(grand.interest)}</td>
            <td className="p-1 text-right">{showMoney(grand.commission)}</td>
            <td className="p-1 text-right">{showMoney(grand.cheque)}</td>
            <td className="p-1 text-right">{showMoney(grand.tds)}</td>
          </tr>
        </tbody>
      </table>
      {modified ? <p className="mt-3">* changed after the report was made</p> : null}
      {report.records.some((r) => r.extension_period === 0) ? (
        <p className="mt-1">Same day: no new interest or commission.</p>
      ) : null}
      {/* The reference block: once, small, after the grand total, no rates (Q109). */}
      <footer className="print-reference mt-4 text-[8pt] text-gray-700" data-testid="report-reference">
        <dl className="flex flex-wrap gap-x-6 gap-y-1">
          <div>
            <dt className="inline font-semibold">Report</dt> <dd className="inline">{report.report_id}</dd>
          </div>
          <div>
            <dt className="inline font-semibold">Mode</dt>{" "}
            <dd className="inline">
              {report.mode} ({MODE_LABEL[report.mode]})
            </dd>
          </div>
          <div>
            <dt className="inline font-semibold">Status</dt> <dd className="inline">{STATUS_TEXT[report.status]}</dd>
          </div>
          {headerLines(report).map((line) => (
            <div key={line.label}>
              <dt className="inline font-semibold">{line.label}</dt> <dd className="inline">{line.value}</dd>
            </div>
          ))}
        </dl>
      </footer>
    </article>
  );
}

export function ReportPrintPage({ reportId }: { reportId: string }) {
  const { data: report, isPending, isError } = useApproval(reportId);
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
        <Button size="sm" onClick={print} disabled={!report}>
          <Printer /> Print
        </Button>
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
      {report ? <ReportSheet report={report} /> : null}
    </div>
  );
}
