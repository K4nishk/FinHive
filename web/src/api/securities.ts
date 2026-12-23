import { etagOf, request, requestJson } from "./client";
import type {
  DepositExtend,
  Matches,
  ExtendRequest,
  Security,
  SecurityCreate,
  SecurityDetail,
  SecurityPatch,
  Page,
  PaidOffRequest,
  PendingApproval,
} from "./types";

/** The securities (the default) and the Deposits list answer the same routes (Q209). */
const BASE = "/api/securities";
type Base = "/api/securities" | "/api/deposits";
const PAGE_SIZE = 500;

/** Every security, page by page through the cursor (decision Q30: client-side grid to about 10,000). */
export async function listAllSecurities(signal?: AbortSignal, base: Base = BASE): Promise<Security[]> {
  const securities: Security[] = [];
  let cursor: string | null = null;
  do {
    const query = new URLSearchParams({ limit: String(PAGE_SIZE) });
    if (cursor) query.set("cursor", cursor);
    const page: Page<Security> = await requestJson<Page<Security>>(`${base}?${query}`, { signal });
    securities.push(...page.items);
    cursor = page.next_cursor ?? null;
  } while (cursor);
  return securities;
}

export function getSecurity(referenceId: string, base: Base = BASE): Promise<SecurityDetail> {
  return requestJson<SecurityDetail>(`${base}/${encodeURIComponent(referenceId)}`);
}

type Versioned = Pick<Security, "reference_id" | "row_version">;

/** A single edit goes straight through, guarded by If-Match: the row's version (W0). */
export function patchSecurity(security: Versioned, patch: SecurityPatch, base: Base = BASE): Promise<SecurityDetail> {
  return requestJson<SecurityDetail>(`${base}/${encodeURIComponent(security.reference_id)}`, {
    method: "PATCH",
    body: patch,
    ifMatch: etagOf(security.row_version),
  });
}

/** The server mints the reference id (lane L: a clash gets the next one). */
export function createSecurity(body: SecurityCreate, base: Base = BASE): Promise<SecurityDetail> {
  return requestJson<SecurityDetail>(base, { method: "POST", body });
}

export async function deleteSecurity(security: Versioned, base: Base = BASE): Promise<void> {
  await request(`${base}/${encodeURIComponent(security.reference_id)}`, {
    method: "DELETE",
    ifMatch: etagOf(security.row_version),
  });
}

/** More than one security: a proposal for the approval queue, answered with 202 (Q33). */
export function requestBulkDelete(securities: Pick<Security, "reference_id">[]): Promise<PendingApproval> {
  return requestJson<PendingApproval>(`${BASE}/bulk-delete`, {
    method: "POST",
    body: { reference_ids: securities.map((l) => l.reference_id) },
  });
}

export type ExtendOutcome = { kind: "applied"; security: SecurityDetail } | { kind: "queued"; reportId: string };

/** Today's real API: one security is 200 and the security (If-Match), several are 202 and a report. The mock follows Q74: 202 for any number. */
export async function extendSecurities(
  securities: Versioned[],
  terms: Omit<ExtendRequest, "reference_ids">,
): Promise<ExtendOutcome> {
  const response = await request(`${BASE}/extend`, {
    method: "POST",
    body: { ...terms, reference_ids: securities.map((l) => l.reference_id) },
    ifMatch: securities.length === 1 ? etagOf(securities[0]!.row_version) : undefined,
  });
  if (response.status === 202)
    return { kind: "queued", reportId: ((await response.json()) as PendingApproval).report_id };
  return { kind: "applied", security: (await response.json()) as SecurityDetail };
}

/** 201 and a report: the security stays until the owner approves it. */
export async function requestPaidOff(referenceId: string, body: PaidOffRequest): Promise<string> {
  const result = await requestJson<{ report_id: string }>(`${BASE}/${encodeURIComponent(referenceId)}/paid-off`, {
    method: "POST",
    body,
  });
  return result.report_id;
}

/** The server's export (Q35): the CSV text, with the formula guard already applied. */
export async function fetchSecuritiesExport(base: Base = BASE): Promise<string> {
  const response = await request(`${base}/export?format=csv`);
  return response.text();
}

/** One deposit, extended at once (no approvals on the Deposits list yet). */
export function extendDeposit(deposit: Versioned, body: DepositExtend): Promise<SecurityDetail> {
  return requestJson<SecurityDetail>(`/api/deposits/${encodeURIComponent(deposit.reference_id)}/extend`, {
    method: "POST",
    body,
    ifMatch: etagOf(deposit.row_version),
  });
}

/** The reference ids of each list that have a twin in the other (Q209). */
export function fetchMatches(): Promise<Matches> {
  return requestJson<Matches>("/api/deposits/matches");
}
