// "The math" under a deposits report: the sums of each row written out, so a person can check any
// figure by hand. It only reads the figures the server worked out; it works nothing out itself.
import type { ReportRow } from "@/api/types";
import { formatRate, parseRate, showRupees } from "@/lib/money";

const rate = (stored: string): string => {
  const scaled = parseRate(stored);
  return scaled === null ? stored : formatRate(scaled);
};

/** The lines of one row, or none while a figure is missing. */
export function mathLines(r: ReportRow): string[] {
  const { interest_amount: interest, commission_amount: commission, tds_amount: tds, chq_amount: cheque } = r;
  if (interest == null || commission == null || tds == null || cheque == null || r.balance_amount == null) return [];
  if (r.extension_period === 0) return ["Same day: no interest and no commission."];
  const time = `${r.extension_period}/${r.extension_period_unit === "months" ? 12 : 365}`;
  const amount = showRupees(r.amount);
  return [
    `Interest: ${amount} x ${rate(r.interest_rate)}/100 x ${time} = ${showRupees(interest)}`,
    r.tds_flag ? `TDS: 10% of ${showRupees(interest)} = ${showRupees(tds)}` : "TDS: not ticked, so 0",
    `CHQ: ${showRupees(interest)} - ${showRupees(tds)} = ${showRupees(cheque)}`,
    `Commission: ${amount} x ${rate(r.commission_rate)}/100 x ${time} = ${showRupees(commission)}`,
    `Balance: ${showRupees(interest)} - ${showRupees(commission)} = ${showRupees(r.balance_amount)}`,
  ];
}

export function DepositMath({ records }: { records: ReportRow[] }) {
  return (
    <details className="border-t border-border px-1 py-2 text-sm" data-testid="deposit-math">
      <summary className="cursor-pointer font-medium">The math</summary>
      <p className="mt-2 text-xs text-muted-foreground">
        Interest and commission are worked out on a 365-day year (or 12 months). Each figure is rounded to the nearest
        rupee.
      </p>
      <ul className="mt-2 flex flex-col gap-3">
        {records.map((r) => (
          <li key={r.id ?? r.reference_id} data-math={r.reference_id}>
            <p className="font-medium">
              {r.reference_id} · <span className="person-name">{r.borrower_name}</span> ·{" "}
              <span className="person-name">{r.depositor_name}</span>
            </p>
            {mathLines(r).map((line) => (
              <p key={line} className="tabular-nums text-muted-foreground">
                {line}
              </p>
            ))}
          </li>
        ))}
      </ul>
    </details>
  );
}
