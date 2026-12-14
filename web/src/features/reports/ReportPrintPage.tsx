// The print view (rules 15 and 16): an A4 landscape "Loan interest report" in the desktop's layout,
// for a report in any status. It is a React route (`/reports/<id>/print`, see lib/route.ts), printed
// with the browser's own print. Every value is a React text node: nothing here writes HTML.
//   - A pending report says "Pending approval: not final".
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
import { periodText, totalsFor } from "./ReportTable";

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

export function ReportSheet({ report }: { report: ReportDetail }) {
  const totals = totalsFor(report.records);
  const modified = report.records.some((r) => r.original_period != null);
  return (
    <article
      aria-label="Loan interest report"
      className="print-sheet mx-auto my-4 w-full max-w-[1123px] bg-white p-6 text-xs text-black shadow-sm"
    >
      <h1 className="text-lg font-semibold">Loan interest report</h1>
      {report.status === "pending" ? (
        <p className="my-2 border border-black px-2 py-1 text-sm font-semibold">
          Pending approval: not final
          {report.expires_at
            ? `, expires ${new Date(report.expires_at).toLocaleDateString("en-IN", { timeZone: "Asia/Kolkata" })}`
            : null}
        </p>
      ) : null}
      <dl className="my-3 grid grid-cols-[max-content_1fr] gap-x-4 gap-y-1">
        <dt className="font-semibold">Report</dt>
        <dd>{report.report_id}</dd>
        <dt className="font-semibold">Mode</dt>
        <dd>
          {report.mode} <span className="text-gray-600">({MODE_LABEL[report.mode]})</span>
        </dd>
        <dt className="font-semibold">Status</dt>
        <dd>{STATUS_TEXT[report.status]}</dd>
        {headerLines(report).map((line) => (
          <div key={line.label} className="contents">
            <dt className="font-semibold">{line.label}</dt>
            <dd>{line.value}</dd>
          </div>
        ))}
      </dl>

      <table className="w-full border-collapse text-left">
        <thead>
          <tr className="border-y border-black">
            {[
              "Ref ID",
              "Borrower",
              "Depositor",
              "Amount",
              "Giving",
              "Due",
              "New giving",
              "New due",
              "Rate %",
              "Comm %",
              "Period",
              "Unit",
              "TDS",
              "Interest",
              "Commission",
              "TDS Amt",
              "CHQ Amt",
            ].map((h) => (
              <th key={h} className="p-1 font-semibold">
                {h}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {report.records.map((r) => (
            <tr key={r.id ?? r.reference_id} className="border-b border-gray-300" data-record={r.reference_id}>
              <td className="p-1">
                {r.reference_id}
                {r.original_period != null ? <span aria-label="changed after the report was made">*</span> : null}
              </td>
              <td className="p-1">{r.borrower_name}</td>
              <td className="p-1">{r.depositor_name}</td>
              <td className="p-1 text-right">{showMoney(r.amount)}</td>
              <td className="p-1">{formatDate(r.giving_date)}</td>
              <td className="p-1">{formatDate(r.due_date)}</td>
              <td className="p-1">{formatDate(r.post_extension_giving_date)}</td>
              <td className="p-1">{formatDate(r.post_extension_due_date)}</td>
              <td className="p-1 text-right">{r.interest_rate}</td>
              <td className="p-1 text-right">{r.commission_rate}</td>
              <td className="p-1">{periodText(r.extension_period, r.extension_period_unit)}</td>
              <td className="p-1">{r.extension_period === 0 ? "" : r.extension_period_unit}</td>
              <td className="p-1">{r.tds_flag ? "Yes" : "No"}</td>
              <td className="p-1 text-right">{showMoney(r.interest_amount)}</td>
              <td className="p-1 text-right">{showMoney(r.commission_amount)}</td>
              <td className="p-1 text-right">{showMoney(r.tds_amount)}</td>
              <td className="p-1 text-right">{showMoney(r.chq_amount)}</td>
            </tr>
          ))}
        </tbody>
        <tfoot>
          <tr className="border-t-2 border-black font-semibold">
            <td className="p-1" colSpan={3}>
              Totals
            </td>
            <td className="p-1 text-right">{showMoney(totals.amount)}</td>
            <td colSpan={9} />
            <td className="p-1 text-right">{showMoney(totals.interest)}</td>
            <td className="p-1 text-right">{showMoney(totals.commission)}</td>
            <td className="p-1 text-right">{showMoney(totals.tds)}</td>
            <td className="p-1 text-right">{showMoney(totals.cheque)}</td>
          </tr>
        </tfoot>
      </table>
      {modified ? <p className="mt-3">* changed after the report was made</p> : null}
      {report.records.some((r) => r.extension_period === 0) ? (
        <p className="mt-1">Same day: no new interest or commission.</p>
      ) : null}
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
