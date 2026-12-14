// The report sums, exact (REQ_APPROVALS_MODIFY.md, "The sums"; the desktop's InterestCalculator).
// Money is counted in paise as BigInt, so nothing drifts, and every figure is rounded half up to
// paise. Interest = amount x rate x period / 1200 (months) or / 36500 (days). Commission is the same
// sum with the commission rate, whatever TDS says (Q77). TDS is 10% of the interest when ticked. The
// cheque is the interest less the TDS. A 0-period row ("Same day") has no new interest or commission
// and keeps both dates.
import { addToDate } from "./dates";

export type Unit = "months" | "days";

/** Rate % as a whole number of ten-thousandths (2.5 -> 25000), or null when it is not a plain decimal. */
export function parseRate(text: string): bigint | null {
  const match = /^(\d+)(?:\.(\d{1,4}))?$/.exec(text.trim());
  if (!match) return null;
  return BigInt(match[1]!) * 10000n + BigInt((match[2] ?? "").padEnd(4, "0") || "0");
}

/** A rate as typed in a Modify row: a plain decimal with at most two places (the ledger keeps two), as ten-thousandths. */
export function parseInterestInput(text: string): bigint | null {
  return /^\d+(?:\.\d{1,2})?$/.test(text.trim()) ? parseRate(text) : null;
}

/** Ten-thousandths back to a rate without trailing zeros: 150000n -> "15", 135000n -> "13.5". */
export function formatRate(scaled: bigint): string {
  const fraction = String(scaled % 10000n)
    .padStart(4, "0")
    .replace(/0+$/, "");
  return fraction ? `${scaled / 10000n}.${fraction}` : String(scaled / 10000n);
}

/** A row's total rate (interest + commission) in ten-thousandths, or null if either is not a plain decimal. */
export function totalRateOf(row: { interest_rate: string; commission_rate: string }): bigint | null {
  const interest = parseRate(row.interest_rate);
  const commission = parseRate(row.commission_rate);
  return interest === null || commission === null ? null : interest + commission;
}

/** Half up for non-negative values. */
function divRound(numerator: bigint, denominator: bigint): bigint {
  return (2n * numerator + denominator) / (2n * denominator);
}

export const toPaise = (rupees: number): bigint => BigInt(Math.round(rupees * 100));

export function sumPaise(amount: number, rate: string, period: number, unit: Unit): bigint {
  const scaled = parseRate(rate);
  if (scaled === null || period <= 0) return 0n;
  return divRound(toPaise(amount) * scaled * BigInt(period), 10000n * (unit === "months" ? 1200n : 36500n));
}

/** 12345 paise -> "123.45". */
export function formatPaise(paise: bigint): string {
  const whole = paise / 100n;
  const fraction = String(paise % 100n).padStart(2, "0");
  return `${whole}.${fraction}`;
}

/** "123.45" -> 12345n. Anything that is not a money string counts as 0. */
export function paiseOf(text: string | null | undefined): bigint {
  const match = /^(\d+)(?:\.(\d{1,2}))?$/.exec((text ?? "").trim());
  return match ? BigInt(match[1]!) * 100n + BigInt((match[2] ?? "").padEnd(2, "0") || "0") : 0n;
}

export interface RowInput {
  amount: number;
  interestRate: string;
  commissionRate: string;
  tds: boolean;
  period: number;
  unit: Unit;
  giving: string | null;
  due: string | null;
}

export interface RowResult {
  interest: string;
  commission: string;
  tds: string;
  cheque: string;
  newGiving: string | null;
  newDue: string | null;
}

export function calcRow(row: RowInput): RowResult {
  if (row.period === 0) {
    return {
      interest: "0.00",
      commission: "0.00",
      tds: "0.00",
      cheque: "0.00",
      newGiving: row.giving,
      newDue: row.due,
    };
  }
  const interest = sumPaise(row.amount, row.interestRate, row.period, row.unit);
  const commission = sumPaise(row.amount, row.commissionRate, row.period, row.unit);
  const tds = row.tds ? divRound(interest, 10n) : 0n;
  const base = row.due ?? row.giving;
  return {
    interest: formatPaise(interest),
    commission: formatPaise(commission),
    tds: formatPaise(tds),
    cheque: formatPaise(interest - tds),
    newGiving: base, // the old due date becomes the new giving date
    newDue: base ? addToDate(base, row.period, row.unit) : null,
  };
}

export interface Totals {
  amount: string;
  interest: string;
  commission: string;
  tds: string;
  cheque: string;
}

export function totalsOf(
  rows: {
    amount: number;
    interest: string | null;
    commission: string | null;
    tds: string | null;
    cheque: string | null;
  }[],
): Totals {
  const add = (pick: (r: (typeof rows)[number]) => string | null) =>
    rows.reduce((sum, r) => sum + paiseOf(pick(r)), 0n);
  return {
    amount: formatPaise(rows.reduce((sum, r) => sum + toPaise(r.amount), 0n)),
    interest: formatPaise(add((r) => r.interest)),
    commission: formatPaise(add((r) => r.commission)),
    tds: formatPaise(add((r) => r.tds)),
    cheque: formatPaise(add((r) => r.cheque)),
  };
}

const grouped = new Intl.NumberFormat("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });

/** "1234567.5" -> "12,34,567.50" for the screen. A missing figure shows as a dash. */
export function showMoney(text: string | number | null | undefined): string {
  if (text === null || text === undefined || text === "") return "-";
  return grouped.format(typeof text === "number" ? text : Number(text));
}
