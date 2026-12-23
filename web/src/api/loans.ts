import { etagOf, request, requestJson } from "./client";
import type {
  DepositExtend,
  Matches,
  ExtendRequest,
  Loan,
  LoanCreate,
  LoanDetail,
  LoanPatch,
  Page,
  PaidOffRequest,
  PendingApproval,
} from "./types";

/** The securities (the default) and the Deposits list answer the same routes (Q209). */
const BASE = "/api/loans";
type Base = "/api/loans" | "/api/deposits";
const PAGE_SIZE = 500;

/** Every loan, page by page through the cursor (decision Q30: client-side grid to about 10,000). */
export async function listAllLoans(signal?: AbortSignal, base: Base = BASE): Promise<Loan[]> {
  const loans: Loan[] = [];
  let cursor: string | null = null;
  do {
    const query = new URLSearchParams({ limit: String(PAGE_SIZE) });
    if (cursor) query.set("cursor", cursor);
    const page: Page<Loan> = await requestJson<Page<Loan>>(`${base}?${query}`, { signal });
    loans.push(...page.items);
    cursor = page.next_cursor ?? null;
  } while (cursor);
  return loans;
}

export function getLoan(referenceId: string, base: Base = BASE): Promise<LoanDetail> {
  return requestJson<LoanDetail>(`${base}/${encodeURIComponent(referenceId)}`);
}

type Versioned = Pick<Loan, "reference_id" | "row_version">;

/** A single edit goes straight through, guarded by If-Match: the row's version (W0). */
export function patchLoan(loan: Versioned, patch: LoanPatch, base: Base = BASE): Promise<LoanDetail> {
  return requestJson<LoanDetail>(`${base}/${encodeURIComponent(loan.reference_id)}`, {
    method: "PATCH",
    body: patch,
    ifMatch: etagOf(loan.row_version),
  });
}

/** The server mints the reference id (lane L: a clash gets the next one). */
export function createLoan(body: LoanCreate, base: Base = BASE): Promise<LoanDetail> {
  return requestJson<LoanDetail>(base, { method: "POST", body });
}

export async function deleteLoan(loan: Versioned, base: Base = BASE): Promise<void> {
  await request(`${base}/${encodeURIComponent(loan.reference_id)}`, {
    method: "DELETE",
    ifMatch: etagOf(loan.row_version),
  });
}

/** More than one loan: a proposal for the approval queue, answered with 202 (Q33). */
export function requestBulkDelete(loans: Pick<Loan, "reference_id">[]): Promise<PendingApproval> {
  return requestJson<PendingApproval>(`${BASE}/bulk-delete`, {
    method: "POST",
    body: { reference_ids: loans.map((l) => l.reference_id) },
  });
}

export type ExtendOutcome = { kind: "applied"; loan: LoanDetail } | { kind: "queued"; reportId: string };

/** Today's real API: one loan is 200 and the loan (If-Match), several are 202 and a report. The mock follows Q74: 202 for any number. */
export async function extendLoans(
  loans: Versioned[],
  terms: Omit<ExtendRequest, "reference_ids">,
): Promise<ExtendOutcome> {
  const response = await request(`${BASE}/extend`, {
    method: "POST",
    body: { ...terms, reference_ids: loans.map((l) => l.reference_id) },
    ifMatch: loans.length === 1 ? etagOf(loans[0]!.row_version) : undefined,
  });
  if (response.status === 202)
    return { kind: "queued", reportId: ((await response.json()) as PendingApproval).report_id };
  return { kind: "applied", loan: (await response.json()) as LoanDetail };
}

/** 201 and a report: the loan stays until the owner approves it. */
export async function requestPaidOff(referenceId: string, body: PaidOffRequest): Promise<string> {
  const result = await requestJson<{ report_id: string }>(`${BASE}/${encodeURIComponent(referenceId)}/paid-off`, {
    method: "POST",
    body,
  });
  return result.report_id;
}

/** The server's export (Q35): the CSV text, with the formula guard already applied. */
export async function fetchLoansExport(base: Base = BASE): Promise<string> {
  const response = await request(`${base}/export?format=csv`);
  return response.text();
}

/** One deposit, extended at once (no approvals on the Deposits list yet). */
export function extendDeposit(deposit: Versioned, body: DepositExtend): Promise<LoanDetail> {
  return requestJson<LoanDetail>(`/api/deposits/${encodeURIComponent(deposit.reference_id)}/extend`, {
    method: "POST",
    body,
    ifMatch: etagOf(deposit.row_version),
  });
}

/** The reference ids of each list that have a twin in the other (Q209). */
export function fetchMatches(): Promise<Matches> {
  return requestJson<Matches>("/api/deposits/matches");
}
