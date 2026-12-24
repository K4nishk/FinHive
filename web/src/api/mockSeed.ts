// Made-up securities for the stand-in server. No real name or amount.
import type { Security, SecurityStatus } from "./types";
import { SECURITY_STATUSES } from "./types";
import { addToDate } from "@/lib/dates";

/** A security with the detail-only fields the list does not carry. */
export interface Stored extends Security {
  created_at: string;
  updated_at: string;
}

/** An id that once belonged to a deleted security: the import refuses it (Q51). */
export const DEMO_DELETED_ID = "2025_01_900";

/** Cells that start with a formula character, so the export guard has something to show (CWE-1236). */
const FORMULA_NAMES: Record<number, string> = __DEMO_FILE__
  ? { 10: "+91 meera nair" }
  : {
      7: "=sum(1+1)",
      8: "-anil rao",
      9: "@home securities",
      10: "+91 meera nair",
    };

export function seedSecurities(count: number): Stored[] {
  const first = ["anil", "deepak", "kavita", "lakshmi", "meera", "pooja", "ravi", "sunita", "suresh", "vikram"];
  const last = ["iyer", "kumar", "menon", "nair", "rao", "sharma", "verma"];
  const rows: Stored[] = [];
  const perMonth = new Map<string, number>();
  for (let i = 1; i <= count; i += 1) {
    const month = ((i * 7) % 12) + 1;
    const year = 2025 + (i % 2);
    const day = ((i * 11) % 27) + 1;
    const giving = `${year}-${String(month).padStart(2, "0")}-${String(day).padStart(2, "0")}`;
    const key = giving.slice(0, 7);
    const n = (perMonth.get(key) ?? 0) + 1;
    perMonth.set(key, n);
    const period = [3, 6, 12][i % 3]!;
    rows.push({
      reference_id: `${key.replace("-", "_")}_${String(n).padStart(3, "0")}`,
      borrower_name: FORMULA_NAMES[i] ?? `${first[i % first.length]} ${last[(i * 3) % last.length]}`,
      borrower_group: `bg${(i % 13) + 1}`, // bg1..bg13: exact match must not confuse bg1 with bg13
      depositor_name: `${first[(i * 5) % first.length]} ${last[(i * 2) % last.length]}`,
      depositor_group: i % 4 === 0 ? null : `dg${(i % 5) + 1}`,
      amount: 25_000 * ((i % 40) + 1),
      giving_date: giving,
      due_period: period,
      due_date: addToDate(giving, period, "months"),
      status: SECURITY_STATUSES[i % SECURITY_STATUSES.length] as SecurityStatus,
      row_version: 1,
      created_at: `${giving}T09:00:00Z`,
      updated_at: `${giving}T09:00:00Z`,
    });
  }
  return rows;
}
