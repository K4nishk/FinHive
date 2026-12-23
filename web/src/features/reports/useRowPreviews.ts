// What a changed row will read after Save changes, worked out by the SERVER's calculator
// (`POST /api/calculations`, nothing saved) while the draft is open (Q69). The calculator picks
// securities by filter, not by id, so each changed row asks for its own borrower and depositor and takes
// the line with its reference id. A same-day row (Period 0) is not a calculation: the server's own
// rule (Q79) is amounts of 0.00 and the dates it already had, so that is shown without a call.
import { useQueries } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { calculate } from "@/api/reports";
import type { ReportRow } from "@/api/types";
import { calcRow, type RowResult } from "@/lib/money";
import { changedRecords, commissionText, periodOf, type Draft } from "./modifyDraft";

export type Preview = { state: "ready"; result: RowResult } | { state: "loading" } | { state: "failed" };

/** Waits for typing to pause, so a half-typed period does not ask the server for every keystroke. */
function useSettled<T>(value: T, ms: number): T {
  const [settled, setSettled] = useState(value);
  useEffect(() => {
    const timer = setTimeout(() => setSettled(value), ms);
    return () => clearTimeout(timer);
  }, [value, ms]);
  return settled;
}

export function useRowPreviews(records: ReportRow[], draft: Draft | null): Record<number, Preview> {
  const settled = useSettled(draft, 250);
  const asked = settled ? changedRecords(records, settled) : [];
  const queries = useQueries({
    queries: asked.map((record) => {
      const row = settled![record.id!]!;
      const period = periodOf(row.period);
      // Q113: the typed interest rate, and the commission that follows it (the report's total less it).
      const commission = commissionText(record, row);
      const interest = commission === null ? null : row.interest.trim();
      return {
        queryKey: ["row-preview", record.reference_id, interest, commission, period, row.unit, row.tds],
        enabled: period !== null && period > 0 && interest !== null && commission !== null,
        staleTime: 30_000,
        retry: false,
        queryFn: async (): Promise<RowResult> => {
          const filters = {
            borrower_name: record.borrower_name,
            depositor_name: record.depositor_name,
            ...(record.borrower_group ? { borrower_group: record.borrower_group } : {}),
            ...(record.depositor_group ? { depositor_group: record.depositor_group } : {}),
          };
          const answer = await calculate({
            mode: "Both",
            interest_rate: interest!,
            commission_rate: commission!,
            extension_period: period!,
            extension_period_unit: row.unit,
            tds_flag: row.tds,
            filters,
          });
          const line = answer.lines.find((l) => l.reference_id === record.reference_id);
          if (!line) throw new Error("not in the calculation");
          return {
            interest: line.interest_amount,
            commission: line.commission_amount,
            tds: line.tds_amount,
            cheque: line.chq_amount,
            newGiving: line.post_extension_giving_date,
            newDue: line.post_extension_due_date,
          };
        },
      };
    }),
  });
  const out: Record<number, Preview> = {};
  const answerOf = new Map(asked.map((record, i) => [record.id!, queries[i]!]));
  for (const record of draft ? changedRecords(records, draft) : []) {
    const row = draft![record.id!]!;
    const period = periodOf(row.period);
    const commission = commissionText(record, row);
    if (period === null || commission === null) continue; // Save is blocked with the reason; the row shows "…"
    if (period === 0) {
      out[record.id!] = {
        state: "ready",
        result: calcRow({
          amount: record.amount,
          interestRate: row.interest.trim(),
          commissionRate: commission,
          tds: row.tds,
          period: 0,
          unit: row.unit,
          giving: record.giving_date,
          due: record.due_date,
        }),
      };
      continue;
    }
    const was = settled?.[record.id!];
    const same =
      was && was.period === row.period && was.unit === row.unit && was.tds === row.tds && was.interest === row.interest;
    const q = answerOf.get(record.id!);
    out[record.id!] =
      !same || !q
        ? { state: "loading" }
        : q.isError
          ? { state: "failed" }
          : q.data
            ? { state: "ready", result: q.data }
            : { state: "loading" };
  }
  return out;
}
