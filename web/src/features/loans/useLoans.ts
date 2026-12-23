import { useMutation, useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useRef, useState } from "react";
import { toast } from "sonner";
import { ApiError } from "@/api/client";
import {
  createLoan,
  deleteLoan,
  extendDeposit,
  extendLoans,
  fetchMatches,
  getLoan,
  listAllLoans,
  patchLoan,
  requestBulkDelete,
  requestPaidOff,
} from "@/api/loans";
import type { DepositExtend, ExtendRequest, Loan, LoanCreate, LoanPatch, PaidOffRequest } from "@/api/types";
import { approvalsKey } from "@/features/approvals/useApprovals";
import { EditBatcher } from "./editBatcher";
import { SECURITIES, type Ledger } from "./ledger";

export const loansKey = ["loans"] as const;
export const depositsKey = ["deposits"] as const;
export const matchesKey = ["matches"] as const;

const keyOf = (ledger: Ledger) => (ledger.list === "loans" ? loansKey : depositsKey);

/** Every row of one list, held in memory only: no persister, no localStorage (decision Q36). */
export function useLoans(ledger: Ledger = SECURITIES) {
  return useQuery({
    queryKey: keyOf(ledger),
    queryFn: ({ signal }) => listAllLoans(signal, ledger.base),
    staleTime: 30_000,
  });
}

/** The marks both grids show. Read again after any write, since it is worked out from the rows. */
export function useMatches() {
  return useQuery({ queryKey: matchesKey, queryFn: fetchMatches, staleTime: 30_000 });
}

const rematch = (client: QueryClient) => void client.invalidateQueries({ queryKey: matchesKey });

function setLoans(client: QueryClient, key: readonly string[], update: (loans: Loan[]) => Loan[]): void {
  client.setQueryData<Loan[]>(key, (loans) => (loans ? update(loans) : loans));
}

function replaceLoan(client: QueryClient, key: readonly string[], loan: Loan): void {
  setLoans(client, key, (loans) => loans.map((l) => (l.reference_id === loan.reference_id ? loan : l)));
}

/** Plain words for the user. Never a name or an amount: the reference id is enough. */
export function describeError(
  error: unknown,
  referenceId?: string,
  outcome = "The edit was undone.",
  ledger: Ledger = SECURITIES,
): string {
  const ref = referenceId ? `${ledger.Noun} ${referenceId}: ` : "";
  if (!(error instanceof ApiError)) return `${ref}the server could not be reached. ${outcome}`;
  switch (error.code) {
    case "edit_conflict":
      return `${ref}someone else changed it first. Their version is shown. ${outcome}`;
    case "validation_failed":
      return `${ref}the server did not accept that value. ${outcome}`;
    case "loan_not_active":
      return `${ref}the ${ledger.noun} is paid off and archived, so it refuses changes. ${outcome}`;
    case "loan_not_found":
      return `${ref}the ${ledger.noun} is no longer in the ledger. ${outcome}`;
    case "if_match_required":
      return `${ref}the edit carried no version, so the server would not take it. ${outcome}`;
    case "forbidden":
      return `${ref}your role cannot make this change (403). ${outcome}`;
    case "session_unavailable":
      return `${ref}FinHive could not renew your sign-in just now. Your session is kept. Try again. ${outcome}`;
    case "unauthenticated":
    case "token_expired":
      return "Your session ended. Sign in again.";
    default:
      return `${ref}the server refused the change (${error.code}). ${outcome}`;
  }
}

/**
 * Single-cell edits: shown at once (decision Q32), batched per loan, sent with If-Match.
 * 409: the server's version replaces the row. Any other failure: the edited fields roll back.
 */
export function useCellEdits(ledger: Ledger = SECURITIES) {
  const client = useQueryClient();
  const key = keyOf(ledger);
  const originals = useRef(new Map<string, LoanPatch>());
  const [saving, setSaving] = useState(0);

  const batcher = useMemo(
    () =>
      new EditBatcher<LoanPatch>({
        async send(ref, change) {
          const current = client.getQueryData<Loan[]>(key)?.find((l) => l.reference_id === ref);
          if (!current) return;
          setSaving((n) => n + 1);
          try {
            const saved = await patchLoan(current, change, ledger.base);
            // Keep edits made while this request was in flight on screen.
            replaceLoan(client, key, { ...saved, ...(batcher.pendingFor(ref) ?? {}) });
            forgetOriginals(ref, change);
            rematch(client);
          } catch (error) {
            if (error instanceof ApiError && error.code === "edit_conflict") {
              batcher.discard(ref);
              originals.current.delete(ref);
              try {
                replaceLoan(client, key, await getLoan(ref, ledger.base));
              } catch {
                void client.invalidateQueries({ queryKey: key });
              }
            } else {
              rollback(ref, change);
            }
            const conflict = error instanceof ApiError && error.code === "edit_conflict";
            const outcome = conflict ? "Your edit was not saved." : "The edit was undone.";
            toast.error(describeError(error, ref, outcome, ledger));
          } finally {
            setSaving((n) => n - 1);
          }
        },
      }),
    // `key` and `ledger` are fixed for the life of a grid: each list has its own.
    [client, key, ledger],
  );

  function forgetOriginals(ref: string, change: LoanPatch): void {
    const saved = originals.current.get(ref);
    if (!saved) return;
    for (const key of Object.keys(change) as (keyof LoanPatch)[]) delete saved[key];
    if (Object.keys(saved).length === 0) originals.current.delete(ref);
  }

  function rollback(ref: string, change: LoanPatch): void {
    const saved = originals.current.get(ref) ?? {};
    const restore: LoanPatch = {};
    for (const key of Object.keys(change) as (keyof LoanPatch)[]) {
      if (key in saved) Object.assign(restore, { [key]: saved[key] });
    }
    setLoans(client, key, (loans) => loans.map((l) => (l.reference_id === ref ? { ...l, ...restore } : l)));
    forgetOriginals(ref, change);
  }

  function editCell(loan: Loan, patch: LoanPatch): void {
    const saved = originals.current.get(loan.reference_id) ?? {};
    for (const key of Object.keys(patch) as (keyof LoanPatch)[]) {
      if (!(key in saved)) Object.assign(saved, { [key]: loan[key] });
    }
    originals.current.set(loan.reference_id, saved);
    setLoans(client, key, (loans) => loans.map((l) => (l.reference_id === loan.reference_id ? { ...l, ...patch } : l)));
    batcher.add(loan.reference_id, patch);
  }

  // Leaving the tab sends what is queued, so no edit is silently lost.
  useEffect(() => () => void batcher.flushAll(), [batcher]);

  return { editCell, saving: saving > 0 };
}

/** Deletes, duplicates and creates wait for the server (decision Q32). */
export function useLoanWrites(ledger: Ledger = SECURITIES) {
  const client = useQueryClient();
  const key = keyOf(ledger);

  const remove = useMutation({
    mutationFn: (loan: Loan) => deleteLoan(loan, ledger.base),
    onSuccess: (_void, loan) => {
      setLoans(client, key, (loans) => loans.filter((l) => l.reference_id !== loan.reference_id));
      rematch(client);
      toast.success(`${ledger.Noun} ${loan.reference_id} deleted.`);
    },
    onError: (error, loan) => {
      toast.error(describeError(error, loan.reference_id, "Nothing was deleted.", ledger));
      if (error instanceof ApiError && error.code === "edit_conflict") void client.invalidateQueries({ queryKey: key });
    },
  });

  const create = useMutation({
    mutationFn: (body: LoanCreate) => createLoan(body, ledger.base),
    onSuccess: (loan) => {
      setLoans(client, key, (loans) => [loan, ...loans]);
      rematch(client);
      toast.success(`${ledger.Noun} ${loan.reference_id} created.`);
    },
    onError: (error) => toast.error(describeError(error, undefined, "Nothing was created.", ledger)),
  });

  const bulkDelete = useMutation({
    mutationFn: (loans: Loan[]) => requestBulkDelete(loans),
    onSuccess: (accepted, loans) => {
      void client.invalidateQueries({ queryKey: approvalsKey });
      toast.success(
        `${loans.length} loans sent for approval as ${accepted.report_id}. They stay until an owner approves the deletion.`,
      );
    },
    onError: (error) => toast.error(describeError(error, undefined, "Nothing was sent.")),
  });

  /** Q74: one loan and several both go to the owner as a report (202). A 200 (today's real API for one id) still reads as applied. */
  const extend = useMutation({
    mutationFn: ({ loans, terms }: { loans: Loan[]; terms: Omit<ExtendRequest, "reference_ids"> }) =>
      extendLoans(loans, terms),
    onSuccess: (outcome, { loans }) => {
      if (outcome.kind === "applied") {
        replaceLoan(client, key, outcome.loan);
        rematch(client);
        toast.success(`Loan ${outcome.loan.reference_id} extended.`);
      } else {
        void client.invalidateQueries({ queryKey: approvalsKey });
        toast.success(
          loans.length === 1
            ? `Loan ${loans[0]!.reference_id} sent for approval as ${outcome.reportId}.`
            : `${loans.length} loans sent for approval as ${outcome.reportId}.`,
        );
      }
    },
    onError: (error, { loans }) => {
      toast.error(
        describeError(error, loans.length === 1 ? loans[0]!.reference_id : undefined, "Nothing was extended."),
      );
      if (error instanceof ApiError && error.code === "edit_conflict") void client.invalidateQueries({ queryKey: key });
    },
  });

  /** 201 and a report: the loan stays until the owner approves. */
  const paidOff = useMutation({
    mutationFn: ({ loan, body }: { loan: Loan; body: PaidOffRequest }) => requestPaidOff(loan.reference_id, body),
    onSuccess: (reportId, { loan }) => {
      void client.invalidateQueries({ queryKey: approvalsKey });
      toast.success(`Loan ${loan.reference_id}: paid-off request ${reportId} sent for approval.`);
    },
    onError: (error, { loan }) => toast.error(describeError(error, loan.reference_id, "Nothing was sent.")),
  });

  /** The Deposits list: applied at once, one row. */
  const extendNow = useMutation({
    mutationFn: ({ loan, body }: { loan: Loan; body: DepositExtend }) => extendDeposit(loan, body),
    onSuccess: (saved) => {
      replaceLoan(client, key, saved);
      rematch(client);
      toast.success(`${ledger.Noun} ${saved.reference_id} extended.`);
    },
    onError: (error, { loan }) => {
      toast.error(describeError(error, loan.reference_id, "Nothing was extended.", ledger));
      if (error instanceof ApiError && error.code === "edit_conflict") void client.invalidateQueries({ queryKey: key });
    },
  });

  return { remove, create, bulkDelete, extend, extendNow, paidOff };
}

/** A copy of a loan's fields, for the server to save under a new reference id it mints itself. */
export function duplicateOf(loan: Loan): LoanCreate {
  return {
    borrower_name: loan.borrower_name,
    borrower_group: loan.borrower_group,
    depositor_name: loan.depositor_name,
    depositor_group: loan.depositor_group,
    amount: loan.amount,
    giving_date: loan.giving_date,
    due_period: loan.due_period,
    due_date: loan.due_date,
  };
}
