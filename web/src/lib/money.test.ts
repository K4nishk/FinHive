import { describe, expect, it } from "vitest";
import { calcRow, formatPaise, parseRate, totalsOf } from "./money";

const base = {
  amount: 100000,
  interestRate: "2",
  commissionRate: "0",
  tds: false,
  giving: "2025-01-01",
  due: "2025-04-01",
} as const;

describe("the report sums (REQ_APPROVALS_MODIFY.md, The sums)", () => {
  it("months: amount x rate x months / 1200", () => {
    const r = calcRow({ ...base, period: 3, unit: "months" });
    expect(r).toMatchObject({ interest: "500.00", commission: "0.00", tds: "0.00", cheque: "500.00" });
  });

  it("days: amount x rate x days / 36500, rounded half up to paise", () => {
    // 100000 x 2 x 10 / 36500 = 54.7945...
    const r = calcRow({ ...base, period: 10, unit: "days" });
    expect(r.interest).toBe("54.79");
  });

  it("TDS is 10% of the interest and the cheque is the interest less the TDS", () => {
    const months = calcRow({ ...base, period: 3, unit: "months", tds: true, commissionRate: "1" });
    expect(months).toMatchObject({ interest: "500.00", tds: "50.00", cheque: "450.00", commission: "250.00" });
    const days = calcRow({ ...base, period: 10, unit: "days", tds: true, commissionRate: "1" });
    expect(days).toMatchObject({ interest: "54.79", tds: "5.48", cheque: "49.31", commission: "27.40" }); // 5.479 -> 5.48, 27.397 -> 27.40
  });

  it("commission does not depend on TDS (Q77): the same with TDS off or on, and TDS only adds its own amount", () => {
    const off = calcRow({ ...base, period: 3, unit: "months", tds: false, commissionRate: "5" });
    expect(off).toMatchObject({ commission: "1250.00", tds: "0.00", cheque: "500.00" }); // 100000 x 5 x 3 / 1200
    const on = calcRow({ ...base, period: 3, unit: "months", tds: true, commissionRate: "5" });
    expect(on).toMatchObject({ commission: "1250.00", tds: "50.00", cheque: "450.00" });
    const days = calcRow({ ...base, period: 10, unit: "days", tds: false, commissionRate: "1" });
    expect(days.commission).toBe("27.40"); // 100000 x 1 x 10 / 36500
  });

  it("rounds a half paise up", () => {
    // 30 x 1 x 1 / 1200 = 0.025 rupees = 2.5 paise -> 3 paise
    expect(calcRow({ ...base, amount: 30, interestRate: "1", period: 1, unit: "months" }).interest).toBe("0.03");
  });

  it("new giving date is the old due date; new due date adds calendar months or days", () => {
    const months = calcRow({ ...base, due: "2026-01-31", period: 1, unit: "months" });
    expect(months).toMatchObject({ newGiving: "2026-01-31", newDue: "2026-02-28" });
    const days = calcRow({ ...base, due: "2026-01-31", period: 10, unit: "days" });
    expect(days).toMatchObject({ newGiving: "2026-01-31", newDue: "2026-02-10" });
  });

  it("a 0 row keeps both dates and has no new interest or commission, even with TDS ticked", () => {
    const r = calcRow({ ...base, period: 0, unit: "days", tds: true, commissionRate: "1" });
    expect(r).toEqual({
      interest: "0.00",
      commission: "0.00",
      tds: "0.00",
      cheque: "0.00",
      newGiving: "2025-01-01",
      newDue: "2025-04-01",
    });
  });

  it("totals add the paise exactly", () => {
    const rows = [
      { amount: 1000.1, interest: "0.10", commission: "0.00", tds: "0.01", cheque: "0.09" },
      { amount: 2000.2, interest: "0.20", commission: "0.00", tds: "0.02", cheque: "0.18" },
    ];
    expect(totalsOf(rows)).toEqual({
      amount: "3000.30",
      interest: "0.30",
      commission: "0.00",
      tds: "0.03",
      cheque: "0.27",
    });
  });

  it("reads rates as plain decimals only", () => {
    expect(parseRate("2.5")).toBe(25000n);
    expect(parseRate("")).toBeNull();
    expect(parseRate("-1")).toBeNull();
    expect(parseRate("1e3")).toBeNull();
    expect(formatPaise(5n)).toBe("0.05");
  });
});
