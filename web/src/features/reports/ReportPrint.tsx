// The print view (rules 15 and 16): an in-page A4 landscape "Loan interest report" in the desktop's
// layout, for a report in any status. A pending report says "Pending approval: not final". A 0-day
// row reads "Same day" with no new interest or commission and unchanged dates. A row changed after the report was
// made carries an asterisk and the footnote. It is drawn into the page body (a portal) as a full
// cover, so the print CSS can hide the app and let the sheet flow over as many pages as it needs.
import { ArrowLeft, Printer } from "lucide-react";
import { useState } from "react";
import { createPortal } from "react-dom";
import type { ReportDetail } from "@/api/types";
import { Button } from "@/components/ui/button";
import { showMoney } from "@/lib/money";
import { formatDate } from "@/lib/utils";
import { MODE_LABEL } from "@/features/approvals/approvalFlow";
import { periodText, totalsFor } from "./ReportTable";

const STATUS_TEXT = { pending: "Pending", approved: "Approved", rejected: "Rejected", reverted: "Reverted" } as const;

export function formatWhen(iso: string | null | undefined): string {
  return iso ? new Date(iso).toLocaleString("en-IN", { dateStyle: "medium", timeStyle: "short" }) : "";
}

const who = (name: string | null | undefined, at: string | null | undefined, none: string) =>
  name || at ? `${name ?? "Unknown"}, ${formatWhen(at)}` : none;

export function ReportPrint({ report, onBack }: { report: ReportDetail; onBack: () => void }) {
  const [note, setNote] = useState<string | null>(null);
  const totals = totalsFor(report.records);
  const modified = report.records.some((r) => r.changed_from);

  function print() {
    try {
      window.print();
    } catch {
      setNote("This preview frame blocked printing, so nothing was sent to a printer.");
    }
  }

  return createPortal(
    <div
      className="print-overlay fixed inset-0 z-40 overflow-auto bg-muted"
      role="dialog"
      aria-label={`Print ${report.report_id}`}
    >
      <div className="no-print sticky top-0 z-10 flex flex-wrap items-center gap-3 border-b border-border bg-background px-4 py-2">
        <Button variant="outline" size="sm" onClick={onBack}>
          <ArrowLeft /> Back
        </Button>
        <Button size="sm" onClick={print}>
          <Printer /> Print
        </Button>
        <p className="text-xs text-muted-foreground">
          The preview frame blocks printing; the real app prints this page on A4 landscape.
          {note ? (
            <span role="status" className="ml-1 text-destructive">
              {note}
            </span>
          ) : null}
        </p>
      </div>

      <article
        aria-label="Loan interest report"
        className="print-sheet mx-auto my-4 w-full max-w-[1123px] bg-white p-6 text-xs text-black shadow-sm"
      >
        <h1 className="text-lg font-semibold">Loan interest report</h1>
        {report.status === "pending" ? (
          <p className="my-2 border border-black px-2 py-1 text-sm font-semibold">Pending approval: not final</p>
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
          <dt className="font-semibold">Created</dt>
          <dd>{who(report.created_by, report.created_at, "")}</dd>
          <dt className="font-semibold">Last modified</dt>
          <dd>{who(report.modified_by, report.modified_at, "Not modified")}</dd>
          <dt className="font-semibold">Approved</dt>
          <dd>{who(report.approved_by, report.approved_at, "Not approved")}</dd>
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
                  {r.changed_from ? <span aria-label="changed after the report was made">*</span> : null}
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
    </div>,
    document.body,
  );
}
