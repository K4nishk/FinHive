// The report sums, exact (REQ_APPROVALS_MODIFY.md, "The sums"; the desktop's InterestCalculator).
// Money is counted in paise as BigInt, so nothing drifts, and every figure is rounded half up to
// paise. Interest = amount x rate x period / 1200 (months) or / 36000 (days; Q187: a day is 1/30 of a month). Commission is the same
// sum with the commission rate, whatever TDS says (Q77). TDS is 10% of the interest when ticked. The
// cheque is the interest less the TDS. A 0-period row ("Same day") has no new interest or commission
// and keeps both dates.
import { addToDate } from "./dates";

export type Unit = "months" | "days";

/** A plain decimal with up to `places` decimals, as ten-thousandths. ".5" and "5." count: the browser's number box and the server take both. */
function scaled(text: string, places: number): bigint | null {
  const match = new RegExp(`^(\\d*)(?:\\.(\\d{0,${places}}))?$`).exec(text.trim());
  if (!match || (!match[1] && !match[2])) return null;
  return BigInt(match[1] || "0") * 10000n + BigInt((match[2] ?? "").padEnd(4, "0") || "0");
}

/** Rate % as a whole number of ten-thousandths (2.5 -> 25000), or null when it is not a plain decimal of up to four places. */
export function parseRate(text: string): bigint | null {
  return scaled(text, 4);
}

/** A rate as typed in a Modify row: a plain decimal with at most two places (the ledger keeps two), as ten-thousandths. */
export function parseInterestInput(text: string): bigint | null {
  return scaled(text, 2);
}

/** The most a rate typed into Extend, Paid off or the calculator may be (the API: 0 to 100). */
const MAX_RATE = 100n * 10000n;

/**
 * Why a typed Annual Interest or Commission Rate cannot be sent, in the field's own words, or null.
 * The API takes 0 to 100 with at most two decimals on every route a person types a rate into: the
 * ledger keeps two, so a third would be rounded away beside amounts worked out at the unrounded rate.
 */
export function rateProblem(text: string, kind: "interest" | "commission"): string | null {
  if (text.trim() === "") return `Enter the annual ${kind} rate.`;
  const value = parseInterestInput(text);
  if (value === null || value > MAX_RATE) {
    return `Annual ${kind} rate must be a number from 0 to 100, with at most two decimals.`;
  }
  return null;
}

/** The rate as the API wants it ("0.5" for ".5", no spaces or leading zeros), or null when `rateProblem` has a complaint. */
export function rateToSend(text: string): string | null {
  const value = parseInterestInput(text);
  return value === null || value > MAX_RATE ? null : formatRate(value);
}

/** A whole number from `min` to `max` (a period, an amount), or null. "12.0" is 12; "12.5", "1e2" and "0x10" are not. */
export function wholeNumber(text: string, min: number, max: number): number | null {
  const match = /^(\d+)(?:\.0*)?$/.exec(text.trim());
  if (!match) return null;
  const value = Number(match[1]);
  return value >= min && value <= max ? value : null;
}

/** The most a security amount may be, in whole rupees (the API: 10^12). */
export const MAX_AMOUNT = 10 ** 12;
export const AMOUNT_PROBLEM = "The amount is whole rupees, from 0 to 1,000,000,000,000.";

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
  return divRound(toPaise(amount) * scaled * BigInt(period), 10000n * (unit === "months" ? 1200n : 36000n));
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
  /** Deposits only: interest less commission. */
  balance?: string | null;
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

/**
 * One deposits row (the owner's rule of 2026-12-23): days over 365 (months over 12), the cheque is the
 * interest less the TDS, the balance is the interest less the commission, and every figure is
 * rounded to a whole rupee before it is used again. No date moves.
 */
export function depositRow(row: Omit<RowInput, "giving" | "due">): RowResult {
  const rupees = (rate: string): bigint => {
    const scaled = parseRate(rate);
    if (scaled === null || row.period <= 0) return 0n;
    const perYear = row.unit === "months" ? 12n : 365n;
    return divRound(toPaise(row.amount) * scaled * BigInt(row.period), 100n * 1000000n * perYear);
  };
  const interest = rupees(row.interestRate);
  const commission = rupees(row.commissionRate);
  const tds = row.tds ? divRound(interest, 10n) : 0n;
  return {
    interest: formatPaise(interest * 100n),
    commission: formatPaise(commission * 100n),
    tds: formatPaise(tds * 100n),
    cheque: formatPaise((interest - tds) * 100n),
    balance: balanceOf(formatPaise(interest * 100n), formatPaise(commission * 100n)),
    newGiving: null,
    newDue: null,
  };
}

/** Interest less commission, as money text. It is below zero when the commission is the larger. */
export function balanceOf(interest: string, commission: string): string {
  const paise = paiseOf(interest) - paiseOf(commission);
  return paise < 0n ? `-${formatPaise(-paise)}` : formatPaise(paise);
}

/** A monthly rate as the yearly one the API takes (x 12), or null when it is no rate or is over 100 a year. */
export function yearlyRate(monthly: string): string | null {
  const value = parseInterestInput(monthly);
  return value === null || value * 12n > MAX_RATE ? null : formatRate(value * 12n);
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

const wholeRupees = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 0 });

/** "3699.00" -> "3,699": a deposits figure, which is a whole rupee already. A missing figure shows as a dash. */
export function showRupees(text: string | number | null | undefined): string {
  if (text === null || text === undefined || text === "") return "-";
  return wholeRupees.format(Number(text));
}
