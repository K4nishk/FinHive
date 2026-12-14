// The print view (rules 15 and 16): an A4 landscape "Loan interest report" in the desktop's layout,
// for a report in any status. It is a React route (`/reports/<id>/print`, see lib/route.ts), printed
// with the browser's own print. Every value is a React text node: nothing here writes HTML.
//   - The columns are the screen's (Q105); the rows are in one section per borrower (Q107), each section
//     a block-level `section` with its own table, after the first on a new page (Q108) with the column
//     headers repeated if it runs on; the grand total ends the last table, then the reference block once
//     in small text (Q109).
//   - A pending report says "Pending approval: not final" at the top of every page (Q110): it is in the
//     header group of every section's table.
//   - A 0-day row reads "Same day" with its amount, no new interest or commission, and unchanged dates.
//   - A row changed after the report was made (its period, unit or TDS, Q70, or its rates, Q131) carries
//     an asterisk and the footnote.
// Page numbers are an `@page` margin box (index.css): Chromium draws them, and a browser that does
// not support margin boxes prints with its own page numbers.
import { ArrowLeft, Printer } from "lucide-react";
import { useState, type ReactNode } from "react";
import type { ReportDetail } from "@/api/types";
import { Button } from "@/components/ui/button";
import { MODE_LABEL } from "@/features/approvals/approvalFlow";
import { useApproval } from "@/features/approvals/useApprovals";
import { leavePrint } from "@/lib/route";
import { showMoney } from "@/lib/money";
import { formatDate, formatWhen } from "@/lib/utils";
import { rateWasOf } from "./ReportTable";
import { groupBorrowers, periodShort, rateTotalLabel, totalsOfRows, type Section } from "./sections";

/** A row changed after the report was made: its period, unit or TDS (Q70) or its rate pair (Q131). */
const changedAfter = (r: ReportDetail["records"][number]) => r.original_period != null || rateWasOf(r) !== null;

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
 * it at the top of every page (Q110) with the column headers, with the report's expiry date (lane DEL,
 * Q121), shown on India's calendar. Keep it one element.
 */
export function PendingBanner({ expiresAt }: { expiresAt?: string | null }) {
  return (
    <p className="my-2 border border-black px-2 py-1 text-sm font-semibold">
      Pending approval: not final
      {expiresAt ? `, expires ${new Date(expiresAt).toLocaleDateString("en-IN", { timeZone: "Asia/Kolkata" })}` : null}
    </p>
  );
}

const MONEY_HEADS = ["Interest Amount", "Commission Amount", "CHQ Amount", "TDS Amount"] as const;
const WIDTH = 9; // Depositor, Amount, New Giving Date, New Due Date, Period and the four money columns

// Column widths, so the separate tables of the sections line up like one table (they are fixed layout).
const COLUMN_WIDTHS = ["22%", "11%", "11%", "11%", "7%", "9.5%", "9.5%", "9.5%", "9.5%"] as const;

type Totals = ReturnType<typeof totalsOfRows>;

/**
 * One borrower's table: the header group (the pending banner on a pending report, then the column
 * headers) so the browser repeats it on every page the section runs onto, the section's rows and
 * subtotal, and on the LAST section the grand total and the notes. The tables sit in block-level
 * `section` elements because `break-before` is only dependable on a block box: a table row group
 * ignored it when Chromium printed the single-table layout to PDF.
 */
function SectionTable(props: {
  report: ReportDetail;
  section: Section | null;
  grand: Totals | null;
  notes: ReactNode;
}) {
  const { report, section, grand, notes } = props;
  const subtotal = section ? totalsOfRows(section.rows) : null;
  return (
    <section className="print-section" data-section={section?.key}>
      <table className="mt-2 w-full table-fixed border-collapse text-left">
        <colgroup>
          {COLUMN_WIDTHS.map((width, i) => (
            <col key={i} style={{ width }} />
          ))}
        </colgroup>
        <thead>
          {report.status === "pending" ? (
            <tr>
              <th colSpan={WIDTH} className="p-0 text-left font-normal">
                <PendingBanner expiresAt={report.expires_at} />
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
        {section && subtotal ? (
          <tbody>
            <tr className="section-header" data-testid="section-header">
              <th colSpan={WIDTH} scope="colgroup" className="pb-1 pt-3 text-left text-sm font-semibold">
                <span>{section.name}</span>
                <span className="ml-3 font-normal">{rateTotalLabel(section)}</span>
              </th>
            </tr>
            {section.rows.map((r) => (
              <tr key={r.id ?? r.reference_id} className="border-b border-gray-300" data-record={r.reference_id}>
                <td className="break-words p-1">
                  {r.depositor_name}
                  {changedAfter(r) ? <span aria-label="changed after the report was made">*</span> : null}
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
        ) : null}
        {/* A tbody, not a tfoot: a table footer would repeat on every printed page. */}
        {grand ? (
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
        ) : null}
        {/* The notes are a row of the last table, so the header group (and the pending banner) repeats over them too. */}
        {notes ? (
          <tbody className="print-notes">
            <tr>
              <td colSpan={WIDTH} className="p-0">
                {notes}
              </td>
            </tr>
          </tbody>
        ) : null}
      </table>
    </section>
  );
}

export function ReportSheet({ report }: { report: ReportDetail }) {
  const sections = groupBorrowers(report.records);
  const grand = totalsOfRows(report.records);
  const modified = report.records.some(changedAfter);
  const notes = (
    <>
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
    </>
  );
  const tables = sections.length > 0 ? sections : [null];
  return (
    <article
      aria-label="Loan interest report"
      className="print-sheet mx-auto my-4 w-full max-w-[1123px] bg-white p-6 text-xs text-black shadow-sm"
    >
      <h1 className="text-lg font-semibold">Loan interest report</h1>
      {tables.map((section, i) => {
        const last = i === tables.length - 1;
        return (
          <SectionTable
            key={section?.key ?? "none"}
            report={report}
            section={section}
            grand={last ? grand : null}
            notes={last ? notes : null}
          />
        );
      })}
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
