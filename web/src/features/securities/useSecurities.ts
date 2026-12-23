import { useMutation, useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useRef, useState } from "react";
import { toast } from "sonner";
import { ApiError } from "@/api/client";
import {
  createSecurity,
  deleteSecurity,
  extendDeposit,
  extendSecurities,
  fetchMatches,
  getSecurity,
  listAllSecurities,
  patchSecurity,
  requestBulkDelete,
  requestPaidOff,
} from "@/api/securities";
import type {
  DepositExtend,
  ExtendRequest,
  Security,
  SecurityCreate,
  SecurityPatch,
  PaidOffRequest,
} from "@/api/types";
import { approvalsKey } from "@/features/approvals/useApprovals";
import { EditBatcher } from "./editBatcher";
import { SECURITIES, type Ledger } from "./ledger";

export const securitiesKey = ["securities"] as const;
export const depositsKey = ["deposits"] as const;
export const matchesKey = ["matches"] as const;

const keyOf = (ledger: Ledger) => (ledger.list === "securities" ? securitiesKey : depositsKey);

/** Every row of one list, held in memory only: no persister, no localStorage (decision Q36). */
export function useSecurities(ledger: Ledger = SECURITIES) {
  return useQuery({
    queryKey: keyOf(ledger),
    queryFn: ({ signal }) => listAllSecurities(signal, ledger.base),
    staleTime: 30_000,
  });
}

/** The marks both grids show. Read again after any write, since it is worked out from the rows. */
export function useMatches() {
  return useQuery({ queryKey: matchesKey, queryFn: fetchMatches, staleTime: 30_000 });
}

const rematch = (client: QueryClient) => void client.invalidateQueries({ queryKey: matchesKey });

function setSecurities(
  client: QueryClient,
  key: readonly string[],
  update: (securities: Security[]) => Security[],
): void {
  client.setQueryData<Security[]>(key, (securities) => (securities ? update(securities) : securities));
}

function replaceSecurity(client: QueryClient, key: readonly string[], security: Security): void {
  setSecurities(client, key, (securities) =>
    securities.map((l) => (l.reference_id === security.reference_id ? security : l)),
  );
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
    case "security_not_active":
      return `${ref}the ${ledger.noun} is paid off and archived, so it refuses changes. ${outcome}`;
    case "security_not_found":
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
 * Single-cell edits: shown at once (decision Q32), batched per security, sent with If-Match.
 * 409: the server's version replaces the row. Any other failure: the edited fields roll back.
 */
export function useCellEdits(ledger: Ledger = SECURITIES) {
  const client = useQueryClient();
  const key = keyOf(ledger);
  const originals = useRef(new Map<string, SecurityPatch>());
  const [saving, setSaving] = useState(0);

  const batcher = useMemo(
    () =>
      new EditBatcher<SecurityPatch>({
        async send(ref, change) {
          const current = client.getQueryData<Security[]>(key)?.find((l) => l.reference_id === ref);
          if (!current) return;
          setSaving((n) => n + 1);
          try {
            const saved = await patchSecurity(current, change, ledger.base);
            // Keep edits made while this request was in flight on screen.
            replaceSecurity(client, key, { ...saved, ...(batcher.pendingFor(ref) ?? {}) });
            forgetOriginals(ref, change);
            rematch(client);
          } catch (error) {
            if (error instanceof ApiError && error.code === "edit_conflict") {
              batcher.discard(ref);
              originals.current.delete(ref);
              try {
                replaceSecurity(client, key, await getSecurity(ref, ledger.base));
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

  function forgetOriginals(ref: string, change: SecurityPatch): void {
    const saved = originals.current.get(ref);
    if (!saved) return;
    for (const key of Object.keys(change) as (keyof SecurityPatch)[]) delete saved[key];
    if (Object.keys(saved).length === 0) originals.current.delete(ref);
  }

  function rollback(ref: string, change: SecurityPatch): void {
    const saved = originals.current.get(ref) ?? {};
    const restore: SecurityPatch = {};
    for (const key of Object.keys(change) as (keyof SecurityPatch)[]) {
      if (key in saved) Object.assign(restore, { [key]: saved[key] });
    }
    setSecurities(client, key, (securities) =>
      securities.map((l) => (l.reference_id === ref ? { ...l, ...restore } : l)),
    );
    forgetOriginals(ref, change);
  }

  function editCell(security: Security, patch: SecurityPatch): void {
    const saved = originals.current.get(security.reference_id) ?? {};
    for (const key of Object.keys(patch) as (keyof SecurityPatch)[]) {
      if (!(key in saved)) Object.assign(saved, { [key]: security[key] });
    }
    originals.current.set(security.reference_id, saved);
    setSecurities(client, key, (securities) =>
      securities.map((l) => (l.reference_id === security.reference_id ? { ...l, ...patch } : l)),
    );
    batcher.add(security.reference_id, patch);
  }

  // Leaving the tab sends what is queued, so no edit is silently lost.
  useEffect(() => () => void batcher.flushAll(), [batcher]);

  return { editCell, saving: saving > 0 };
}

/** Deletes, duplicates and creates wait for the server (decision Q32). */
export function useSecurityWrites(ledger: Ledger = SECURITIES) {
  const client = useQueryClient();
  const key = keyOf(ledger);

  const remove = useMutation({
    mutationFn: (security: Security) => deleteSecurity(security, ledger.base),
    onSuccess: (_void, security) => {
      setSecurities(client, key, (securities) => securities.filter((l) => l.reference_id !== security.reference_id));
      rematch(client);
      toast.success(`${ledger.Noun} ${security.reference_id} deleted.`);
    },
    onError: (error, security) => {
      toast.error(describeError(error, security.reference_id, "Nothing was deleted.", ledger));
      if (error instanceof ApiError && error.code === "edit_conflict") void client.invalidateQueries({ queryKey: key });
    },
  });

  const create = useMutation({
    mutationFn: (body: SecurityCreate) => createSecurity(body, ledger.base),
    onSuccess: (security) => {
      setSecurities(client, key, (securities) => [security, ...securities]);
      rematch(client);
      toast.success(`${ledger.Noun} ${security.reference_id} created.`);
    },
    onError: (error) => toast.error(describeError(error, undefined, "Nothing was created.", ledger)),
  });

  const bulkDelete = useMutation({
    mutationFn: (securities: Security[]) => requestBulkDelete(securities),
    onSuccess: (accepted, securities) => {
      void client.invalidateQueries({ queryKey: approvalsKey });
      toast.success(
        `${securities.length} securities sent for approval as ${accepted.report_id}. They stay until an owner approves the deletion.`,
      );
    },
    onError: (error) => toast.error(describeError(error, undefined, "Nothing was sent.")),
  });

  /** Q74: one security and several both go to the owner as a report (202). A 200 (today's real API for one id) still reads as applied. */
  const extend = useMutation({
    mutationFn: ({ securities, terms }: { securities: Security[]; terms: Omit<ExtendRequest, "reference_ids"> }) =>
      extendSecurities(securities, terms),
    onSuccess: (outcome, { securities }) => {
      if (outcome.kind === "applied") {
        replaceSecurity(client, key, outcome.security);
        rematch(client);
        toast.success(`Security ${outcome.security.reference_id} extended.`);
      } else {
        void client.invalidateQueries({ queryKey: approvalsKey });
        toast.success(
          securities.length === 1
            ? `Security ${securities[0]!.reference_id} sent for approval as ${outcome.reportId}.`
            : `${securities.length} securities sent for approval as ${outcome.reportId}.`,
        );
      }
    },
    onError: (error, { securities }) => {
      toast.error(
        describeError(
          error,
          securities.length === 1 ? securities[0]!.reference_id : undefined,
          "Nothing was extended.",
        ),
      );
      if (error instanceof ApiError && error.code === "edit_conflict") void client.invalidateQueries({ queryKey: key });
    },
  });

  /** 201 and a report: the security stays until the owner approves. */
  const paidOff = useMutation({
    mutationFn: ({ security, body }: { security: Security; body: PaidOffRequest }) =>
      requestPaidOff(security.reference_id, body),
    onSuccess: (reportId, { security }) => {
      void client.invalidateQueries({ queryKey: approvalsKey });
      toast.success(`Security ${security.reference_id}: paid-off request ${reportId} sent for approval.`);
    },
    onError: (error, { security }) => toast.error(describeError(error, security.reference_id, "Nothing was sent.")),
  });

  /** The Deposits list: applied at once, one row. */
  const extendNow = useMutation({
    mutationFn: ({ security, body }: { security: Security; body: DepositExtend }) => extendDeposit(security, body),
    onSuccess: (saved) => {
      replaceSecurity(client, key, saved);
      rematch(client);
      toast.success(`${ledger.Noun} ${saved.reference_id} extended.`);
    },
    onError: (error, { security }) => {
      toast.error(describeError(error, security.reference_id, "Nothing was extended.", ledger));
      if (error instanceof ApiError && error.code === "edit_conflict") void client.invalidateQueries({ queryKey: key });
    },
  });

  return { remove, create, bulkDelete, extend, extendNow, paidOff };
}

/** A copy of a security's fields, for the server to save under a new reference id it mints itself. */
export function duplicateOf(security: Security): SecurityCreate {
  return {
    borrower_name: security.borrower_name,
    borrower_group: security.borrower_group,
    depositor_name: security.depositor_name,
    depositor_group: security.depositor_group,
    amount: security.amount,
    giving_date: security.giving_date,
    due_period: security.due_period,
    due_date: security.due_date,
  };
}
