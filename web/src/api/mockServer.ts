// An in-memory stand-in for wave 3's routes (the OpenAPI snapshot of the stacked tree), so the
// screens run before the web client talks to the real server. It follows the contracts the wave
// 3 notes record:
//   - the edit token is the row's `row_version`; the ETag is `"v<n>"`; no If-Match is 428
//     `if_match_required`; a stale one is 409 `edit_conflict` with `current_version` only;
//   - an archived (paid off) security refuses writes: 409 `security_not_active` (Q50);
//   - bulk delete, multi-security extend and a replacing import answer 202 with a report in the queue;
//   - approve, reject and revert are owner only, each with If-Match on the report's row_version;
//     409 `approval_conflicts` (reference ids and report ids only; `force: true` approves anyway),
//     `securities_not_active`, `not_pending`, or the revert reasons; a rejected report keeps its rows (Q49);
//   - preferences: the first PUT names `"v0"`; statuses recompute is owner only.
// Mock data only. State lives in this module's memory and goes when the page closes (Q36).
//
// Demo triggers: an amount above 1,00,00,000 is refused with 422; a borrower name containing
// "conflict" acts as if someone else edited the security first (409); `simulateOtherEdit()` does it
// on purpose.
import { outcomeFor, type Action } from "@/auth/permissions";
import { addMonthsIst } from "@/features/reports/ReportLifecycle";
import { copiesOf, IMPORT_COLUMNS, previewImport } from "@/features/imports/importPreview";
import { parseCsv, toCsv } from "@/lib/csv";
import { todayIso } from "@/lib/dates";
import { calcRow, depositRow, parseInterestInput, parseRate, totalRateOf, totalsOf, type Unit } from "@/lib/money";
import { DEMO_DELETED_ID, seedSecurities, type Stored } from "./mockSeed";
import {
  FEEDBACK_NOTE_MAX,
  type ApiReportStatus,
  type ApprovalConflicts,
  type ApprovalSummary,
  type ImportCommitAccepted,
  type ImportCommitApplied,
  type ImportCreated,
  type Security,
  type SecurityCreate,
  type SecurityDetail,
  type SecurityPatch,
  type CalculatorBody,
  type Preferences,
  type ReportDetail,
  type PanEvent,
  type Person,
  type ReportList,
  type ReportMode,
  type ReportRow,
  type ReportSetup,
  type RowEdit,
  type RowOverride,
  type Role,
  type StatusColours,
} from "./types";

let latencyMs = 220;

/** Tests turn the delay off. */
export function setMockLatency(ms: number): void {
  latencyMs = ms;
}
const MAX_UPLOAD_BYTES = 5 * 1024 * 1024; // the 5 MiB route cap (W0)
const inr = new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR", maximumFractionDigits: 0 });

// ---- State ----------------------------------------------------------------------------------

interface MockReport {
  report_id: string;
  mode: ReportMode;
  list_name: ReportList;
  status: ApiReportStatus;
  actor: "FORM" | "AGENT";
  created_at: string;
  updated_at: string;
  row_version: number;
  records: ReportRow[];
  /** Who last modified and who decided it: a ROLE, never a name or an id (Q98). */
  modified_by_role: Role | null;
  modified_at: string | null;
  decided_by_role: Role | null;
  /** When it was decided (approved, rejected or reverted): the expiry counts from it (Q117 to Q123). */
  decided_at: string | null;
  /** Replace mode: the new field values per reference id. */
  replacements: Record<string, Partial<Security>>;
  /** What each security looked like before the report was applied, for a revert. */
  before: Record<string, Pick<Security, "due_date" | "due_period">>;
  /** The security's row_version right after the report was applied. A later edit blocks a revert. */
  after: Record<string, number>;
}

interface MockState {
  securities: Stored[];
  deposits: Stored[];
  deleted: Set<string>;
  reports: MockReport[];
  reportCounter: number;
  /** By lower-cased name: made-up PANs typed into the stand-in. */
  pans: Map<string, { id: number; pan: string; version: number }>;
  panEvents: PanEvent[];
  prefs: Preferences;
  setups: ReportSetup[];
  imports: Map<string, { table: string[][]; target: "securities" | "deposits"; counts: [number, number, number] }>;
  turns: Map<string, { answered: boolean }>;
}

let state: MockState; // filled by resetMock() at the foot of the file, once every helper exists

function initialState(): MockState {
  state = {
    securities: seedSecurities(600),
    deposits: [],
    deleted: new Set([DEMO_DELETED_ID]),
    reports: [],
    reportCounter: 0,
    pans: new Map(),
    panEvents: [],
    prefs: { theme: "dark", status_colours: {}, row_version: 0 },
    setups: [],
    imports: new Map(),
    turns: new Map(),
  };
  // A small queue to start with, so the Approvals view has something to show. The first two
  // reports share a security (the 12th): approving one of them hits the conflict flow.
  const at = (n: number) => state.securities[n]!;
  queueExtend([at(4), at(5), at(11)], { months: 3, interest: "2" });
  queueDelete([at(11), at(20)]);
  const approved = queueExtend([at(12), at(13)], { months: 3, interest: "2" });
  applyReport(approved);
  mark(approved, "approved");
  const rejected = queuePaidoff(at(16), { paidoff_date: todayIso(), interest_rate: "2" });
  mark(rejected, "rejected");
  seedDeposits();
  if (__DEMO_FILE__) {
    seedPans();
    seedSetups();
  }
  return state;
}

/** Back to the first state. Tests use it; the page never does. */
export function resetMock(): void {
  state = initialState();
}

// ---- Entry point ----------------------------------------------------------------------------

interface Ctx {
  params: string[];
  query: URLSearchParams;
  body: any; // eslint-disable-line @typescript-eslint/no-explicit-any -- each handler validates what it reads
  ifMatch: string | null;
  role: Role;
}
type Handler = (ctx: Ctx) => Response;
type Route = [method: string, pattern: RegExp, action: Action | null, handler: Handler];

export const mockFetch: typeof fetch = async (input, init) => {
  await new Promise((resolve) => setTimeout(resolve, latencyMs));
  const url = new URL(String(input), "http://mock.local");
  const method = (init?.method ?? "GET").toUpperCase();
  const headers = new Headers(init?.headers);
  const role = (headers.get("X-Prototype-Role") ?? "owner") as Role;
  let body: unknown;
  if (typeof FormData !== "undefined" && init?.body instanceof FormData) {
    // The import upload: one `file` part, up to 5 MiB (W-I). Its text is read here, as the server would.
    const parts = [...init.body.entries()];
    const file = parts[0]?.[1];
    if (parts.length !== 1 || parts[0]![0] !== "file" || file === undefined || typeof file === "string") {
      return problem(422, "validation_failed", "The upload is not valid", {
        errors: [{ loc: ["body", "file"], code: parts.length ? "unknown_part" : "file_required" }],
      });
    }
    if (file.size > MAX_UPLOAD_BYTES) return problem(413, "payload_too_large", "Request too large");
    const name = (file as File).name?.toLowerCase() ?? "";
    if (!name.endsWith(".csv") && !name.endsWith(".xlsx")) {
      return problem(422, "validation_failed", "The upload is not valid", {
        errors: [{ loc: ["body", "file"], code: "file_type_not_allowed" }],
      });
    }
    if (file.size === 0)
      return problem(422, "validation_failed", "The upload is not valid", {
        errors: [{ loc: ["body", "file"], code: "file_empty" }],
      });
    body = name.endsWith(".xlsx") ? { file: null } : { file: await readText(file) };
  } else if (typeof init?.body === "string") {
    if (init.body.length > MAX_UPLOAD_BYTES) return problem(413, "payload_too_large", "Request too large");
    try {
      body = JSON.parse(init.body);
    } catch {
      return problem(422, "validation_failed", "The request is not valid");
    }
  }
  for (const [routeMethod, pattern, action, handler] of ROUTES) {
    const match = pattern.exec(url.pathname);
    if (routeMethod !== method || !match) continue;
    if (action && outcomeFor(role, action) === "403") return problem(403, "forbidden", "Your role cannot do this");
    return handler({
      params: match.slice(1).map(decodeURIComponent),
      query: url.searchParams,
      body,
      ifMatch: headers.get("If-Match"),
      role,
    });
  }
  return problem(404, "not_found", "Not found");
};

// ---- Securities ----------------------------------------------------------------------------------

const findSecurity = (ref: string) => state.securities.find((l) => l.reference_id === ref);
const isArchived = (security: Security) => security.status === "Paidoff";
const etag = (version: number) => `"v${version}"`;

function summary(security: Stored): Security {
  const rest: Record<string, unknown> = { ...security };
  delete rest.created_at;
  delete rest.updated_at;
  return rest as Security;
}

function detail(security: Stored): SecurityDetail {
  return {
    ...summary(security),
    is_active: !isArchived(security),
    created_at: security.created_at,
    updated_at: security.updated_at,
    paidoff_pending: pendingReports().some((r) => r.mode === "Paidoff" && refsOf(r).includes(security.reference_id)),
  };
}

function securityResponse(status: number, security: Stored): Response {
  return json(status, detail(security), { ETag: etag(security.row_version) });
}

function touch(security: Stored, change: Partial<Security>): void {
  Object.assign(security, change, { row_version: security.row_version + 1, updated_at: new Date().toISOString() });
}

/** null when the If-Match header names the current version; otherwise the refusal. */
function checkVersion(ifMatch: string | null, current: number): Response | null {
  const named = /^"v(\d+)"$/.exec(ifMatch ?? "");
  if (!named) return problem(428, "if_match_required", "If-Match header required");
  if (Number(named[1]) !== current) {
    return problem(409, "edit_conflict", "The row changed since you loaded it", { current_version: current });
  }
  return null;
}

// Two decimals at most, like the API: the ledger keeps NUMERIC(5, 2).
const parseRateOrNull = (text: string) => parseInterestInput(text);
const notFound = () => problem(404, "security_not_found", "Security not found");
const notActive = () => problem(409, "security_not_active", "The security is paid off and archived");

function listPage({ query }: Ctx): Response {
  const limit = Math.min(Number(query.get("limit") ?? 100), 1000);
  const offset = query.get("cursor") ? Number(atob(query.get("cursor")!)) : 0;
  const items = state.securities.slice(offset, offset + limit).map(summary);
  const next = offset + limit < state.securities.length ? btoa(String(offset + limit)) : null;
  return json(200, { items, total: state.securities.length, next_cursor: next });
}

function readSecurity({ params }: Ctx): Response {
  const security = findSecurity(params[0]!);
  return security ? securityResponse(200, security) : notFound();
}

function patchSecurity({ params, body, ifMatch }: Ctx): Response {
  const security = findSecurity(params[0]!);
  if (!security) return notFound();
  const stale = checkVersion(ifMatch, security.row_version);
  if (stale) return stale;
  if (isArchived(security)) return notActive();
  const change = body as SecurityPatch;
  if (change.amount != null && (change.amount < 0 || change.amount > 10_000_000)) {
    return problem(422, "validation_failed", "The request is not valid", {
      errors: [{ loc: ["body", "amount"], code: "out_of_range" }],
    });
  }
  if (change.borrower_name?.toLowerCase().includes("conflict")) {
    touch(security, {}); // someone else saved first
    return problem(409, "edit_conflict", "The row changed since you loaded it", {
      current_version: security.row_version,
    });
  }
  touch(security, normalise(change));
  return securityResponse(200, security);
}

function deleteSecurity({ params, ifMatch }: Ctx): Response {
  const security = findSecurity(params[0]!);
  if (!security) return notFound();
  const stale = checkVersion(ifMatch, security.row_version);
  if (stale) return stale;
  if (isArchived(security)) return notActive();
  removeSecurity(security);
  return new Response(null, { status: 204 });
}

function removeSecurity(security: Stored): void {
  state.securities.splice(state.securities.indexOf(security), 1);
  state.deleted.add(security.reference_id); // the id is held: never minted again (Q51)
}

function createSecurity({ body }: Ctx): Response {
  const input = body as SecurityCreate;
  if (!input.borrower_name || !input.borrower_group || !input.depositor_name || input.amount < 0) {
    return problem(422, "validation_failed", "The request is not valid");
  }
  return securityResponse(201, insertSecurity(input, mintReferenceId(input.giving_date)));
}

function insertSecurity(input: SecurityCreate, referenceId: string): Stored {
  const now = new Date().toISOString();
  const normal = normalise(input);
  const security: Stored = {
    reference_id: referenceId,
    borrower_name: normal.borrower_name,
    borrower_group: normal.borrower_group,
    depositor_name: normal.depositor_name,
    depositor_group: normal.depositor_group ?? null,
    amount: input.amount,
    giving_date: input.giving_date,
    due_period: input.due_period ?? null,
    due_date: input.due_date ?? null,
    status: "Active",
    row_version: 1,
    created_at: now,
    updated_at: now,
  };
  state.securities.unshift(security);
  return security;
}

/** YYYY_MM_NNN, the next free number in the giving month (the server's job, never the client's). */
function mintReferenceId(givingDate: string): string {
  const prefix = givingDate.slice(0, 7).replace("-", "_");
  const used = [...state.securities.map((l) => l.reference_id), ...state.deleted]
    .filter((id) => id.startsWith(prefix))
    .map((id) => Number(id.slice(8)));
  return `${prefix}_${String(Math.max(0, ...used) + 1).padStart(3, "0")}`;
}

/** Names and groups are stored lowercase (CLAUDE.md). */
function normalise<T extends SecurityPatch>(change: T): T {
  const out = { ...change };
  for (const key of ["borrower_name", "borrower_group", "depositor_name", "depositor_group"] as const) {
    const value = out[key];
    if (typeof value === "string") out[key] = value.trim().toLowerCase();
  }
  return out;
}

/** Plays the part of a second user: bumps a security's version behind the page's back. */
export function simulateOtherEdit(referenceId: string): boolean {
  const security = findSecurity(referenceId);
  if (!security) return false;
  touch(security, { amount: security.amount + 1_000 });
  return true;
}

// ---- Bulk writes that go to the queue --------------------------------------------------------

function requireRefs(body: { reference_ids?: unknown } | undefined): string[] | Response {
  const refs = body?.reference_ids;
  if (!Array.isArray(refs) || refs.length === 0 || refs.some((r) => typeof r !== "string")) {
    return problem(422, "validation_failed", "The request is not valid");
  }
  return [...new Set(refs as string[])];
}

/** Resolves reference ids to securities, or the 404 or 409 that refuses the whole request. */
function resolveActive(refs: string[], list: ReportList = "securities"): Stored[] | Response {
  const found = refs.map(findIn(list));
  if (found.some((l) => !l)) return notFound();
  const securities = found as Stored[];
  return securities.some(isArchived) ? notActive() : securities;
}

function bulkDelete({ body }: Ctx): Response {
  const refs = requireRefs(body);
  if (refs instanceof Response) return refs;
  const securities = resolveActive(refs);
  if (securities instanceof Response) return securities;
  return json(202, { report_id: queueDelete(securities).report_id, status: "pending" });
}

/** Every extension goes to approval as a report, one security or several (Q74: one id is 202, not 200). */
const extendSecurities = (ctx: Ctx) => extendRows(ctx, "securities");
const extendDeposits = (ctx: Ctx) => extendRows(ctx, "deposits");

function extendRows({ body }: Ctx, list: ReportList): Response {
  const refs = requireRefs(body);
  if (refs instanceof Response) return refs;
  const period = Number(body.extension_period);
  if (!Number.isInteger(period) || period < 1 || period > 3650)
    return problem(422, "validation_failed", "The request is not valid");
  const unit: Unit = body.extension_period_unit === "days" ? "days" : "months";
  const tds = body.tds_flag === true;
  const commission = body.commission_rate == null ? "0" : String(body.commission_rate);
  if (parseRateOrNull(commission) === null) return problem(422, "validation_failed", "The request is not valid");
  const securities = resolveActive(refs, list);
  if (securities instanceof Response) return securities;
  const waits = (ref: string) =>
    state.reports.some((r) => r.status === "pending" && r.records.some((row) => row.reference_id === ref));
  if (list === "deposits" && securities.some((d) => waits(d.reference_id)))
    return problem(409, "deposit_in_pending_report", "A report with this deposit is waiting for approval");
  const interest = body.interest_rate == null ? "0" : String(body.interest_rate);
  const report = queueExtend(securities, { months: period, unit, interest, tds, commission }, list);
  return json(202, { report_id: report.report_id, status: "pending" });
}

const markPaidOff = (ctx: Ctx) => paidOffRow(ctx, "securities");
const markDepositPaidOff = (ctx: Ctx) => paidOffRow(ctx, "deposits");

function paidOffRow({ params, body }: Ctx, list: ReportList): Response {
  const security = findIn(list)(params[0]!);
  if (!security) return notFound();
  if (isArchived(security)) return notActive();
  if (typeof body?.paidoff_date !== "string" || body.interest_rate == null)
    return problem(422, "validation_failed", "The request is not valid");
  const terms = { paidoff_date: body.paidoff_date, interest_rate: String(body.interest_rate) };
  const report = queuePaidoff(security, terms, list);
  return json(201, { report_id: report.report_id });
}

// ---- Reports and approvals -------------------------------------------------------------------

function newReport(
  mode: ReportMode,
  records: (id: string) => ReportRow[],
  list_name: ReportList = "securities",
): MockReport {
  state.reportCounter += 1;
  const now = new Date().toISOString();
  const report_id = `RPT_${todayIso().replaceAll("-", "")}_${state.reportCounter}`;
  const report: MockReport = {
    report_id,
    mode,
    list_name,
    status: "pending",
    actor: "FORM",
    created_at: now,
    updated_at: now,
    row_version: 1,
    records: records(report_id),
    modified_by_role: null,
    modified_at: null,
    decided_by_role: null,
    decided_at: null,
    replacements: {},
    before: {},
    after: {},
  };
  state.reports.unshift(report);
  return report;
}

function baseRecord(reportId: string, security: Security, id: number, extra: Partial<ReportRow> = {}): ReportRow {
  const row: ReportRow = {
    id,
    report_id: reportId,
    reference_id: security.reference_id,
    borrower_name: security.borrower_name,
    borrower_group: security.borrower_group,
    depositor_name: security.depositor_name,
    depositor_group: security.depositor_group,
    amount: security.amount,
    giving_date: security.giving_date,
    due_date: security.due_date,
    due_period: security.due_period,
    extension_period: 0,
    extension_period_unit: "months",
    interest_rate: "0",
    commission_rate: "0",
    tds_flag: false,
    interest_amount: null,
    commission_amount: null,
    tds_amount: null,
    chq_amount: null,
    post_extension_giving_date: null,
    post_extension_due_date: null,
    paidoff_date: null,
    row_version: security.row_version,
    ...extra,
  };
  // Q131 (migration 0012): a row keeps the rate pair it was made with; Modify never changes it.
  return { ...row, original_interest_rate: row.interest_rate, original_commission_rate: row.commission_rate };
}

function queueDelete(securities: Stored[]): MockReport {
  return newReport("Delete", (id) => securities.map((l, i) => baseRecord(id, l, i + 1)));
}

interface ExtendTerms {
  months: number;
  unit?: Unit;
  interest: string;
  tds?: boolean;
  commission?: string;
  /** Per-row unit, for a Both report. */
  units?: Record<string, Unit>;
  mode?: ReportMode;
}

/** Each list has its own sums: a deposits row counts days over 365, and its sums move no date. */
const sumsOf = (list: ReportList) => (list === "deposits" ? depositRow : calcRow);
const findIn = (list: ReportList) => (list === "deposits" ? findDeposit : findSecurity);
/** The new dates of a deposits EXTENSION (Q222): the same rule as a security's. */
const newDates = (row: Parameters<typeof calcRow>[0]) => {
  const { newGiving, newDue } = calcRow(row);
  return { post_extension_giving_date: newGiving, post_extension_due_date: newDue };
};

/** One report row for a security, with every figure worked out by the shared sums (lib/money.ts). */
function extendRecord(
  reportId: string,
  security: Security,
  id: number,
  p: ExtendTerms,
  unit: Unit,
  list: ReportList = "securities",
): ReportRow {
  const tds = p.tds === true;
  const commission = p.commission ?? "0"; // the rate stands whether or not TDS is ticked (Q77)
  const out = sumsOf(list)({
    amount: security.amount,
    interestRate: p.interest,
    commissionRate: commission,
    tds,
    period: p.months,
    unit,
    giving: security.giving_date,
    due: security.due_date,
  });
  return baseRecord(reportId, security, id, {
    extension_period: p.months,
    extension_period_unit: unit,
    interest_rate: p.interest,
    commission_rate: commission,
    tds_flag: tds,
    interest_amount: out.interest,
    commission_amount: out.commission,
    tds_amount: out.tds,
    chq_amount: out.cheque,
    balance_amount: out.balance ?? null,
    post_extension_giving_date: out.newGiving,
    post_extension_due_date: out.newDue,
  });
}

function queueExtend(securities: Stored[], p: ExtendTerms, list: ReportList = "securities"): MockReport {
  const unit = p.unit ?? "months";
  return newReport(
    p.mode ?? (unit === "days" ? "Daily" : "Monthly"),
    (id) =>
      securities.map((l, i) => {
        const own = p.units?.[l.reference_id] ?? unit;
        const row = extendRecord(id, l, i + 1, p, own, list);
        if (list !== "deposits") return row;
        const terms = { amount: l.amount, interestRate: p.interest, commissionRate: "0", tds: false };
        return {
          ...row,
          ...newDates({ ...terms, period: p.months, unit: own, giving: l.giving_date, due: l.due_date }),
        };
      }),
    list,
  );
}

function queuePaidoff(
  security: Stored,
  p: { paidoff_date: string; interest_rate: string },
  list: ReportList = "securities",
): MockReport {
  const fields = { interest_rate: p.interest_rate, paidoff_date: p.paidoff_date };
  return newReport("Paidoff", (id) => [baseRecord(id, security, 1, fields)], list);
}

const pendingReports = () => state.reports.filter((r) => r.status === "pending");
const refsOf = (report: MockReport) => report.records.flatMap((r) => (r.reference_id ? [r.reference_id] : []));

function conflictsOf(report: MockReport): ApprovalConflicts {
  const shared = refsOf(report).flatMap((ref) => {
    const others = pendingReports().filter((r) => r.report_id !== report.report_id && refsOf(r).includes(ref));
    return others.length ? [{ reference_id: ref, report_ids: others.map((r) => r.report_id) }] : [];
  });
  const named = refsOf(report).map((ref) => ({ ref, security: findIn(report.list_name)(ref) }));
  const writesSecurity = report.mode !== "Paidoff" && report.mode !== "Delete";
  return {
    shared_with_pending: shared,
    deleted_reference_ids: named.filter((x) => !x.security).map((x) => x.ref),
    inactive_reference_ids: writesSecurity
      ? named.filter((x) => x.security && isArchived(x.security)).map((x) => x.ref)
      : [],
    changed_reference_ids: [],
  };
}

const hasConflicts = (c: ApprovalConflicts) =>
  (c.shared_with_pending?.length ?? 0) +
    (c.deleted_reference_ids?.length ?? 0) +
    (c.inactive_reference_ids?.length ?? 0) >
  0;

function summaryOf(report: MockReport): ApprovalSummary {
  const shared =
    report.status === "pending" ? (conflictsOf(report).shared_with_pending ?? []).map((s) => s.reference_id) : [];
  return {
    report_id: report.report_id,
    mode: report.mode as ApprovalSummary["mode"],
    list_name: report.list_name,
    status: report.status,
    actor: report.actor,
    record_count: report.records.length,
    moves_due_dates: report.records.some((r) => r.post_extension_due_date),
    created_at: report.created_at,
    updated_at: report.updated_at,
    row_version: report.row_version,
    conflict_ref_ids: shared,
    decided_at: report.decided_at,
    expires_at: expiresAt(report),
  };
}

/** When the server deletes the report, as `domain/services/report_expiry.py` counts it (India's calendar): pending 3 months from its making, rejected 7 days and approved or reverted 6 months from the decision. */
function expiresAt(report: MockReport): string {
  if (report.status === "pending") return addMonthsIst(new Date(report.created_at), 3).toISOString();
  const decided = new Date(report.decided_at ?? report.updated_at);
  if (report.status === "rejected") return new Date(decided.getTime() + 7 * 86_400_000).toISOString();
  return addMonthsIst(decided, 6).toISOString();
}

function applyReport(report: MockReport): void {
  for (const record of report.records) {
    const ref = record.reference_id;
    const security = ref ? findIn(report.list_name)(ref) : undefined;
    // A deposits interest report has no new dates: it changes no deposit (Q211).
    if (report.list_name === "deposits" && isExtendMode(report.mode) && !record.post_extension_due_date) continue;
    if (!ref || !security) continue; // a deleted security is skipped when an owner forces the approval
    // A 0-day row ("Same day") is a record only: the security keeps its dates and status (Q68).
    if (isExtendMode(report.mode) && record.extension_period === 0) continue;
    report.before[ref] = { due_date: security.due_date, due_period: security.due_period };
    if (report.mode === "Delete") removeSecurity(security);
    else if (report.mode === "Paidoff") touch(security, { status: "Paidoff" });
    else if (report.mode === "Replace") touch(security, report.replacements[ref] ?? {});
    else {
      const months = record.extension_period_unit === "months" ? record.extension_period : 0;
      touch(security, { due_date: record.post_extension_due_date, due_period: (security.due_period ?? 0) + months });
    }
    report.after[ref] = security.row_version;
  }
}

const isExtendMode = (mode: ReportMode) => mode === "Monthly" || mode === "Daily" || mode === "Both";

/** Marks the report; its version rises by 2 (the claim, then the mark: W-A). */
function mark(report: MockReport, status: ApiReportStatus, by?: Role) {
  report.status = status;
  if (by) report.decided_by_role = by;
  report.row_version += 2;
  report.updated_at = new Date().toISOString();
  report.decided_at = report.updated_at;
  return { report_id: report.report_id, status, row_version: report.row_version };
}

/** The 404, 428 or 409 that stops an approval action, or the report. */
function loadForAction(ctx: Ctx): MockReport | Response {
  const report = state.reports.find((r) => r.report_id === ctx.params[0]);
  if (!report) return problem(404, "not_found", "Not found");
  return checkVersion(ctx.ifMatch, report.row_version) ?? report;
}

const notPending = () => problem(409, "not_pending", "The report is not pending");

function approve(ctx: Ctx): Response {
  const report = loadForAction(ctx);
  if (report instanceof Response) return report;
  if (report.status !== "pending") return notPending();
  const conflicts = conflictsOf(report);
  if ((conflicts.inactive_reference_ids?.length ?? 0) > 0) {
    return problem(409, "securities_not_active", "A security in the report is paid off", { conflicts }); // `force` does not help
  }
  if (hasConflicts(conflicts) && ctx.body?.force !== true) {
    return problem(409, "approval_conflicts", "Another report or a deletion conflicts with this one", { conflicts });
  }
  applyReport(report);
  const result = mark(report, "approved", ctx.role);
  return json(
    200,
    { ...result, overridden: conflicts },
    {
      ETag: etag(result.row_version),
    },
  );
}

function reject(ctx: Ctx): Response {
  const report = loadForAction(ctx);
  if (report instanceof Response) return report;
  if (report.status !== "pending") return notPending();
  const result = mark(report, "rejected", ctx.role); // the rows stay readable (Q49)
  return json(200, result, { ETag: etag(result.row_version) });
}

function revert(ctx: Ctx): Response {
  const report = loadForAction(ctx);
  if (report instanceof Response) return report;
  if (report.status !== "approved") return problem(409, "not_approved", "Only an approved report can be reverted");
  const deposits = report.list_name === "deposits";
  if (report.mode === "Paidoff" && !deposits)
    return problem(409, "paidoff_not_undoable", "A paid-off report cannot be undone");
  if (!isExtendMode(report.mode) && report.mode !== "Paidoff")
    return problem(409, "unrecognized_report_mode", "This kind of report cannot be undone");
  const changed = refsOf(report).some((ref) => {
    const security = findIn(report.list_name)(ref);
    return security !== undefined && ref in report.after && security.row_version !== report.after[ref];
  });
  if (changed) return problem(409, "changed_since_approval", "A security changed after the approval");
  for (const ref of refsOf(report)) {
    const security = findIn(report.list_name)(ref);
    if (security && report.before[ref]) touch(security, report.before[ref]!); // a 0-day row never touched its security
  }
  const result = mark(report, "reverted", ctx.role);
  return json(200, result, { ETag: etag(result.row_version) });
}

function listApprovals({ query }: Ctx): Response {
  const wanted = query.get("status") ?? "pending"; // the real list defaults to pending
  if (!["pending", "approved", "rejected", "reverted"].includes(wanted)) {
    return problem(422, "validation_failed", "The request is not valid");
  }
  const items = state.reports.filter((r) => r.status === wanted).map(summaryOf);
  return json(200, { items, next_cursor: null });
}

/** `GET /api/reports`: the history. `status=all` lists every status; the default is pending. */
function listReports({ query }: Ctx): Response {
  const wanted = query.get("status") ?? "pending";
  if (!["all", "pending", "approved", "rejected", "reverted"].includes(wanted)) {
    return problem(422, "validation_failed", "The request is not valid");
  }
  const items = state.reports.filter((r) => wanted === "all" || r.status === wanted).map(summaryOf);
  return json(200, { items, next_cursor: null });
}

/** `DELETE /api/reports/{id}`: the owner's, a decided report only; 204. The securities are not touched (Q120). */
function deleteReport(ctx: Ctx): Response {
  const report = loadForAction(ctx);
  if (report instanceof Response) return report;
  if (report.status === "pending") return problem(409, "reject_first", "Reject the report first");
  state.reports = state.reports.filter((r) => r !== report);
  return new Response(null, { status: 204 });
}

function readApproval({ params }: Ctx): Response {
  const report = state.reports.find((r) => r.report_id === params[0]);
  if (!report) return problem(404, "not_found", "Not found");
  const body: ReportDetail = {
    ...summaryOf(report),
    records: report.records,
    modified_by_role: report.modified_by_role,
    modified_at: report.modified_at,
    decided_by_role: report.decided_by_role,
  };
  return json(200, body, { ETag: etag(report.row_version) });
}

// ---- The calculator, report generation and the batch save of a modify ----------------------------

const UNITS = ["months", "days"];
const invalid = (loc: (string | number)[] = []) =>
  problem(422, "validation_failed", "The request is not valid", {
    errors: [{ loc: ["body", ...loc], code: "invalid" }],
  });

type CalcBody = Partial<CalculatorBody> & { records?: RowOverride[] };

/** One security as a report line: its own overrides applied over the request's values (api/models/calculations.py). */
interface Resolved {
  security: Stored;
  unit: Unit;
  period: number;
  interest: string;
  commission: string;
  tds: boolean;
}

/** The request's own values, or the 422 that refuses it. Period is 1 to 999: 0 only exists on a pending report's row (Q67). */
function checkInputs(body: CalcBody | undefined, rows: RowOverride[] | undefined): Response | null {
  if (!body || !["Monthly", "Daily", "Both"].includes(String(body.mode))) return invalid(["mode"]);
  if (!Number.isInteger(body.extension_period) || body.extension_period! < 1 || body.extension_period! > 999)
    return invalid(["extension_period"]);
  if (parseInterestInput(String(body.interest_rate)) === null) return invalid(["interest_rate"]);
  if (parseInterestInput(String(body.commission_rate)) === null) return invalid(["commission_rate"]);
  if (body.mode === "Both" && !UNITS.includes(String(body.extension_period_unit)))
    return invalid(["extension_period_unit"]);
  const seen = new Set<string>();
  for (const row of rows ?? []) {
    if (typeof row.reference_id !== "string" || seen.has(row.reference_id)) return invalid(["rows"]);
    seen.add(row.reference_id);
    if (row.extension_period != null && (!Number.isInteger(row.extension_period) || row.extension_period < 1))
      return invalid(["rows", "extension_period"]);
    if (row.extension_period_unit != null && body.mode !== "Both") return invalid(["rows", "extension_period_unit"]);
  }
  return null;
}

function resolveRows(body: CalcBody, securities: Stored[], rows: RowOverride[] = []): Resolved[] {
  return securities.map((security) => {
    const own = rows.find((r) => r.reference_id === security.reference_id);
    const asked = own?.extension_period_unit ?? body.extension_period_unit;
    const unit: Unit =
      body.mode === "Monthly" ? "months" : body.mode === "Daily" ? "days" : asked === "days" ? "days" : "months";
    return {
      security,
      unit,
      period: own?.extension_period ?? body.extension_period!,
      interest: String(own?.interest_rate ?? body.interest_rate),
      commission: String(own?.commission_rate ?? body.commission_rate),
      tds: own?.tds_flag ?? body.tds_flag === true,
    };
  });
}

/** Active securities a filter picks: names and groups are exact matches, lower-cased (api: CalculationFilters). */
function pickByFilters(body: CalcBody): Stored[] {
  const { filters, reference_ids: ids } = body;
  const same = (have: string | null | undefined, want: string | null | undefined) =>
    want == null || (have ?? "").toLowerCase() === want.toLowerCase();
  return state[body.list_name ?? "securities"].filter(
    (l) =>
      !isArchived(l) &&
      (!ids || ids.includes(l.reference_id)) &&
      same(l.borrower_name, filters?.borrower_name) &&
      same(l.borrower_group, filters?.borrower_group) &&
      same(l.depositor_name, filters?.depositor_name) &&
      same(l.depositor_group, filters?.depositor_group) &&
      (!filters?.due_month?.length ||
        (l.due_date !== null && filters.due_month.includes(Number(l.due_date.slice(5, 7))))),
  );
}

function lineOf(r: Resolved, id: number, list: ReportList = "securities"): ReportRow {
  return extendRecord(
    "calc",
    r.security,
    id,
    { months: r.period, interest: r.interest, tds: r.tds, commission: r.commission },
    r.unit,
    list,
  );
}

function calculate({ body }: Ctx): Response {
  const typed = body as CalcBody | undefined;
  const bad = checkInputs(typed, typed?.overrides);
  if (bad) return bad;
  const rows = resolveRows(typed!, pickByFilters(typed!), typed!.overrides);
  const lines = rows.map((row, i) => {
    const r = lineOf(row, i + 1, typed!.list_name);
    const { security } = row;
    return {
      reference_id: security.reference_id,
      borrower_name: security.borrower_name,
      depositor_name: security.depositor_name,
      amount: security.amount,
      giving_date: security.giving_date,
      due_date: security.due_date,
      extension_period: r.extension_period,
      extension_period_unit: r.extension_period_unit,
      interest_rate: r.interest_rate,
      commission_rate: r.commission_rate,
      tds_flag: r.tds_flag,
      interest_amount: r.interest_amount!,
      commission_amount: r.commission_amount!,
      tds_amount: r.tds_amount!,
      chq_amount: r.chq_amount!,
      balance_amount: r.balance_amount,
      post_extension_giving_date: r.post_extension_giving_date,
      post_extension_due_date: r.post_extension_due_date,
      depositor_group: security.depositor_group,
      borrower_group: security.borrower_group,
      due_period: security.due_period,
    };
  });
  const totals = totalsOf(
    lines.map((l) => ({
      amount: l.amount,
      interest: l.interest_amount,
      commission: l.commission_amount,
      tds: l.tds_amount,
      cheque: l.chq_amount,
    })),
  );
  return json(200, {
    mode: typed!.mode,
    lines,
    totals: {
      amount: Number(totals.amount),
      interest: totals.interest,
      commission: totals.commission,
      tds: totals.tds,
    },
  });
}

/** `POST /api/reports`: the securities named in `records`, each with its own overrides (201, `{report_id}` only). */
function generateReport({ body }: Ctx): Response {
  const typed = body as CalcBody | undefined;
  if (!Array.isArray(typed?.records) || typed.records.length === 0) return invalid(["records"]);
  const bad = checkInputs(typed, typed.records);
  if (bad) return bad;
  const securities = resolveActive(
    typed.records.map((r) => r.reference_id),
    typed.list_name,
  );
  if (securities instanceof Response) return securities;
  const rows = resolveRows(typed, securities, typed.records);
  const report = newReport(
    typed.mode as ReportMode,
    (id) => rows.map((row, i) => ({ ...lineOf(row, i + 1, typed.list_name), report_id: id })),
    typed.list_name,
  );
  return json(201, { report_id: report.report_id }, { Location: `/api/approvals/${report.report_id}` });
}

const SAVE_KEYS = ["record_id", "extension_period", "extension_period_unit", "tds_flag"];
/** Q113: a row may also name its new `interest_rate`; `commission_rate` only with it, and only as the total less it. */
const RATE_KEYS = ["interest_rate", "commission_rate"];

/** Ten-thousandths as the two-place text the ledger keeps: 135000n -> "13.50". */
const twoPlaces = (scaled: bigint): string => `${scaled / 10000n}.${String((scaled % 10000n) / 100n).padStart(2, "0")}`;

/** Does this edit name an interest rate other than the row's own? */
const rateMoved = (record: ReportRow, edit: RowEdit): boolean =>
  (edit.interest_rate != null && parseInterestInput(String(edit.interest_rate)) !== parseRate(record.interest_rate)) ||
  (edit.commission_rate != null && parseRate(String(edit.commission_rate)) !== parseRate(record.commission_rate));

/** One transaction: every row is checked first, and nothing is written unless all pass (Q69). */
function saveRecords({ params, body, ifMatch, role }: Ctx): Response {
  const report = state.reports.find((r) => r.report_id === params[0]);
  if (!report) return problem(404, "not_found", "Not found");
  const rows = body?.rows as Record<string, unknown>[] | undefined;
  // A viewer is refused by the route table before this; the version is checked next, then the rest.
  const stale = checkVersion(ifMatch, report.row_version);
  if (stale) return stale;
  if (report.status !== "pending") return notPending();
  if (!isExtendMode(report.mode)) {
    return problem(409, "mode_not_modifiable", "Only Monthly, Daily and Both reports can be modified"); // Paid-off too (Q102)
  }
  if (!Array.isArray(rows) || rows.length === 0) return invalid(["rows"]);
  const plan: { record: ReportRow; edit: RowEdit }[] = [];
  for (const raw of rows) {
    // Anything but the three cells and the two rates is a 422; a commission rate comes only with an interest rate.
    if (
      Object.keys(raw).some((k) => !SAVE_KEYS.includes(k) && !RATE_KEYS.includes(k)) ||
      SAVE_KEYS.some((k) => !(k in raw)) ||
      ("commission_rate" in raw && !("interest_rate" in raw))
    )
      return invalid(["rows"]);
    const edit = raw as unknown as RowEdit;
    const record = report.records.find((r) => r.id === edit.record_id);
    if (!record || plan.some((p) => p.record === record)) return invalid(["rows", "record_id"]);
    if (edit.interest_rate != null && report.list_name === "deposits") {
      const typed = [edit.interest_rate, edit.commission_rate ?? "0"].map((r) => parseInterestInput(String(r)));
      if (typed.some((r) => r === null || r > 1000000n)) return problem(422, "rate_out_of_range", "A rate is 0 to 100");
    } else if (edit.interest_rate != null) {
      const total = totalRateOf(record);
      const interest = parseInterestInput(String(edit.interest_rate));
      if (interest === null || total === null) return invalid(["rows", "interest_rate"]);
      if (interest > total) return problem(422, "rate_out_of_range", "Interest rate is above the total rate");
      if (edit.commission_rate != null && parseRate(String(edit.commission_rate)) !== total - interest)
        return problem(422, "rate_split_mismatch", "Commission rate is not the total less the interest");
    }
    if (
      !Number.isInteger(edit.extension_period) ||
      typeof edit.tds_flag !== "boolean" ||
      !UNITS.includes(edit.extension_period_unit)
    )
      return invalid(["rows"]);
    const changed =
      edit.extension_period !== record.extension_period ||
      edit.extension_period_unit !== record.extension_period_unit ||
      edit.tds_flag !== record.tds_flag ||
      rateMoved(record, edit);
    if (changed && (edit.extension_period < 0 || edit.extension_period > 999))
      return problem(422, "period_out_of_range", "Period must be 0 to 999");
    plan.push({ record, edit });
  }
  let touched = false;
  for (const { record, edit } of plan) {
    if (
      edit.extension_period === record.extension_period &&
      edit.extension_period_unit === record.extension_period_unit &&
      edit.tds_flag === record.tds_flag &&
      !rateMoved(record, edit)
    )
      continue; // sent back as it is: no change, no "original"
    touched = true;
    if (
      record.original_period == null &&
      (edit.extension_period !== record.extension_period ||
        edit.extension_period_unit !== record.extension_period_unit ||
        edit.tds_flag !== record.tds_flag)
    ) {
      record.original_period = record.extension_period;
      record.original_unit = record.extension_period_unit;
      record.original_tds = record.tds_flag;
    }
    if (rateMoved(record, edit) && report.list_name === "deposits") {
      record.interest_rate = twoPlaces(parseInterestInput(String(edit.interest_rate))!); // each rate on its own
      if (edit.commission_rate != null)
        record.commission_rate = twoPlaces(parseInterestInput(String(edit.commission_rate))!);
    } else if (rateMoved(record, edit)) {
      // Q113: the total (interest + commission) stays; the commission follows the interest.
      const total = totalRateOf(record)!;
      const interest = parseInterestInput(String(edit.interest_rate))!;
      record.interest_rate = twoPlaces(interest);
      record.commission_rate = twoPlaces(total - interest);
    }
    const terms = {
      amount: record.amount,
      interestRate: record.interest_rate,
      commissionRate: record.commission_rate,
      tds: edit.tds_flag,
      period: edit.extension_period,
      unit: edit.extension_period_unit,
      giving: record.giving_date,
      due: record.due_date,
    };
    const out = sumsOf(report.list_name)(terms);
    // A deposits sum has no dates. An extension keeps moving them; an interest report still has none.
    const dates =
      report.list_name === "deposits" && record.post_extension_due_date
        ? newDates(terms)
        : { post_extension_giving_date: out.newGiving, post_extension_due_date: out.newDue };
    Object.assign(record, {
      extension_period: edit.extension_period,
      extension_period_unit: edit.extension_period_unit,
      tds_flag: edit.tds_flag,
      interest_amount: out.interest,
      commission_amount: out.commission,
      tds_amount: out.tds,
      chq_amount: out.cheque,
      balance_amount: out.balance ?? null,
      ...dates,
      row_version: record.row_version + 1,
    });
  }
  if (touched) {
    const units = new Set(report.records.map((r) => r.extension_period_unit));
    report.mode = units.size > 1 ? "Both" : units.has("days") ? "Daily" : "Monthly"; // the label follows the rows (Q103)
    report.modified_by_role = role;
    report.modified_at = new Date().toISOString();
    report.row_version += 1;
    report.updated_at = report.modified_at;
  }
  return readApproval({ params: [report.report_id] } as Ctx);
}

/** Plays the part of a second user: bumps a report's version behind the page's back, so Save changes meets a 409. */
export function simulateOtherReportEdit(reportId: string): boolean {
  const report = state.reports.find((r) => r.report_id === reportId);
  if (!report || report.status !== "pending") return false;
  report.row_version += 1;
  return true;
}

// ---- Import ----------------------------------------------------------------------------------

function ledgerView(target: ReportList) {
  const rows: Stored[] = target === "deposits" ? state.deposits : state.securities;
  return {
    active: new Set(rows.filter((l) => !isArchived(l)).map((l) => l.reference_id)),
    archived: new Set(rows.filter(isArchived).map((l) => l.reference_id)),
    deleted: state.deleted,
    idShape: target === "deposits" ? /^D\d{4}_\d{2}_\d+$/ : undefined,
    waiting: new Set(
      state.reports
        .filter((r) => r.mode === "Replace" && r.status === "pending")
        .flatMap((r) => Object.keys(r.replacements)),
    ),
    copies: copiesOf(rows),
  };
}

const FILE_ERROR = (code: string, title: string) =>
  problem(422, "validation_failed", title, { errors: [{ loc: ["body", "file"], code }] });

function createImport({ body, query }: Ctx): Response {
  if (state.imports.size >= 5) return problem(429, "too_many_previews", "Too many previews are waiting", {});
  if (body === undefined || !("file" in body)) return problem(415, "unsupported_media_type", "Unsupported media type"); // the upload must be multipart
  if (typeof body.file !== "string") return FILE_ERROR("file_unreadable", "The file cannot be imported"); // .xlsx is not mocked
  const table = parseCsv(body.file);
  const target = query.get("target") === "deposits" ? "deposits" : "securities";
  const result = previewImport(table, ledgerView(target));
  if (!result.ok) return FILE_ERROR(result.code, "The file cannot be imported");
  const created: ImportCreated = {
    import_id: crypto.randomUUID().replace(/-/g, ""),
    expires_in: 1800,
    target,
    preview: result.preview,
  };
  const { total_new, total_replace, total_invalid } = result.preview;
  state.imports.set(created.import_id, { table, target, counts: [total_new, total_replace, total_invalid] });
  return json(201, created, { Location: `/api/imports/${created.import_id}` });
}

function commitImport({ params, query }: Ctx): Response {
  const entry = state.imports.get(params[0]!);
  if (!entry) return problem(404, "not_found", "Not found");
  if (query.get("target") && query.get("target") !== entry.target)
    return problem(409, "import_target_mismatch", "That preview was made for the other list");
  state.imports.delete(params[0]!); // a preview commits once
  const result = previewImport(entry.table, ledgerView(entry.target));
  if (!result.ok) return FILE_ERROR(result.code, "The file cannot be imported");
  const now = result.preview;
  if (
    now.total_new !== entry.counts[0] ||
    now.total_replace !== entry.counts[1] ||
    now.total_invalid !== entry.counts[2]
  ) {
    return problem(409, "ledger_changed", "The ledger changed since the preview; nothing was imported. Preview again");
  }
  const [header = [], ...rows] = entry.table;
  const names = header.map((h) => h.trim().toLowerCase());
  const cell = (row: string[], name: string) => row[names.indexOf(name)]?.trim() ?? "";
  const refused = new Set(now.problems.map((p) => p.line));
  const replaceIds = new Set(result.replaceIds);
  let inserted = 0;
  const replacements: { ref: string; change: Partial<Security> }[] = [];
  rows.forEach((row, i) => {
    if (refused.has(i + 2)) return;
    const given = cell(row, "reference_id");
    const reference = (ledgerView(entry.target).idShape ?? /^\d{4}_\d{2}_\d{3,}$/).test(given) ? given : null; // a legacy id is replaced by a new one
    const fields: SecurityCreate = {
      borrower_name: cell(row, "borrower_name"),
      borrower_group: cell(row, "borrower_group"),
      depositor_name: cell(row, "depositor_name"),
      depositor_group: cell(row, "depositor_group") || null,
      amount: Number(cell(row, "amount")),
      giving_date: cell(row, "giving_date") || todayIso(), // a blank giving date is only a note in the preview
      due_date: cell(row, "due_date") || null,
    };
    if (reference && replaceIds.has(reference)) {
      const normal = normalise(fields);
      replacements.push({
        ref: reference,
        change: {
          borrower_name: normal.borrower_name,
          borrower_group: normal.borrower_group,
          depositor_name: normal.depositor_name,
          depositor_group: normal.depositor_group ?? null,
          amount: fields.amount,
          giving_date: fields.giving_date,
          due_date: fields.due_date ?? null,
        },
      });
    } else if (entry.target === "deposits") {
      insertDeposit(fields); // the stand-in mints every deposit id
      inserted += 1;
    } else {
      insertSecurity(fields, reference ?? mintReferenceId(fields.giving_date));
      inserted += 1;
    }
  });
  const skipped = now.total_invalid;
  const common = { inserted, skipped, skipped_items: now.problems, skipped_truncated: now.problems_truncated };
  if (replacements.length > 0) {
    const report = newReport(
      "Replace",
      (id) => replacements.map((r, i) => baseRecord(id, { ...findIn(entry.target)(r.ref)!, ...r.change }, i + 1)),
      entry.target,
    );
    for (const r of replacements) report.replacements[r.ref] = r.change;
    const accepted: ImportCommitAccepted = {
      report_id: report.report_id,
      status: "pending",
      queued: replacements.length,
      ...common,
    };
    return json(202, accepted, { Location: `/api/approvals/${report.report_id}` });
  }
  const applied: ImportCommitApplied = { queued: 0, ...common };
  return json(201, applied);
}

function cancelImport({ params }: Ctx): Response {
  return state.imports.delete(params[0]!)
    ? new Response(null, { status: 204 })
    : problem(404, "not_found", "Not found");
}

// ---- Export, preferences, admin, feedback ------------------------------------------------------

function exportSecurities({ query }: Ctx): Response {
  if (query.get("format") === "xlsx") return problem(422, "validation_failed", "XLSX is not mocked here");
  const csv = toCsv(IMPORT_COLUMNS, state.securities as unknown as Record<string, unknown>[]);
  return new Response(csv, {
    status: 200,
    headers: { "Content-Type": "text/csv", "Content-Disposition": 'attachment; filename="loans.csv"' },
  });
}

function readPreferences(): Response {
  return json(200, state.prefs, { ETag: etag(state.prefs.row_version) });
}

const HEX = /^#[0-9a-f]{6}$/i;

function putPreferences({ body, ifMatch }: Ctx): Response {
  const stale = checkVersion(ifMatch, state.prefs.row_version);
  if (stale) return stale;
  const theme = body?.theme;
  const colours = (body?.status_colours ?? {}) as StatusColours;
  const valid = Object.values(colours).every((c) => !c || (HEX.test(c.background) && HEX.test(c.text)));
  if ((theme !== "dark" && theme !== "light" && theme !== null) || !valid)
    return problem(422, "validation_failed", "The request is not valid");
  const lowered: StatusColours = {};
  for (const [status, c] of Object.entries(colours) as [keyof StatusColours, StatusColours[keyof StatusColours]][]) {
    if (c)
      lowered[status] = { background: c.background.toLowerCase(), text: c.text.toLowerCase(), bold: c.bold ?? true };
  }
  const { value_size, heading_size } = body as Partial<Preferences>;
  state.prefs = { theme, status_colours: lowered, value_size, heading_size, row_version: state.prefs.row_version + 1 };
  return json(200, state.prefs, { ETag: etag(state.prefs.row_version) });
}

function recompute(): Response {
  const today = todayIso();
  let changed = 0;
  for (const security of state.securities) {
    if (security.status !== "Active" && security.status !== "Overdue") continue;
    const wanted = security.due_date && security.due_date < today ? "Overdue" : "Active";
    if (wanted !== security.status) {
      touch(security, { status: wanted });
      changed += 1;
    }
  }
  return json(200, { changed });
}

function rateTurn({ params, body }: Ctx): Response {
  const turn = state.turns.get(params[0]!);
  if (!turn?.answered) return problem(404, "not_found", "None of your answers has that id"); // 404, never 403
  const note = body?.note;
  const badNote =
    note != null && (typeof note !== "string" || note.length > FEEDBACK_NOTE_MAX || body?.rating !== "down");
  if ((body?.rating !== "up" && body?.rating !== "down") || badNote)
    return problem(422, "validation_failed", "The request is not valid");
  return new Response(null, { status: 204 });
}

// ---- Ask FinHive: canned answers from the mock ledger -------------------------------------------
// This is not a route of the API (the agent runs in the desktop worker); it stands in for the
// answered turn the panel shows. Every number is computed from the ledger above.

export interface MockTurn {
  turn_id: string;
  question: string;
  state: "answered" | "abstained";
  answer: string;
}

export const CANNED_QUESTIONS = [
  "How many securities are overdue?",
  "What is the total amount of active securities?",
  "Which borrower group has the most securities?",
  "Which three securities are the largest?",
  "What will the repo rate be next year?",
] as const;

function answerFor(question: string): string | null {
  const securities = state.securities;
  switch (question) {
    case CANNED_QUESTIONS[0]:
      return `${securities.filter((l) => l.status === "Overdue").length} of the ${securities.length} securities in the ledger are Overdue.`;
    case CANNED_QUESTIONS[1]: {
      const active = securities.filter((l) => l.status === "Active");
      return `${active.length} active securities add up to ${inr.format(active.reduce((sum, l) => sum + l.amount, 0))}.`;
    }
    case CANNED_QUESTIONS[2]: {
      const counts = new Map<string, number>();
      for (const l of securities) counts.set(l.borrower_group, (counts.get(l.borrower_group) ?? 0) + 1);
      const [group, n] = [...counts].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))[0]!;
      return `Borrower group ${group} has the most securities: ${n}.`;
    }
    case CANNED_QUESTIONS[3]: {
      const top = [...securities]
        .sort((a, b) => b.amount - a.amount || a.reference_id.localeCompare(b.reference_id))
        .slice(0, 3);
      return `The three largest securities are ${top.map((l) => `${l.reference_id} (${inr.format(l.amount)})`).join(", ")}.`;
    }
    default:
      return null;
  }
}

export async function askFinHive(question: string): Promise<MockTurn> {
  await new Promise((resolve) => setTimeout(resolve, latencyMs * 3));
  const turn_id = crypto.randomUUID();
  const answer = answerFor(question);
  state.turns.set(turn_id, { answered: answer !== null });
  return answer
    ? { turn_id, question, state: "answered", answer }
    : {
        turn_id,
        question,
        state: "abstained",
        answer: "I can only answer from the securities in this ledger, so I will not guess at that.",
      };
}

// ---- Deposits (Q209): a second list with the same rows, kept apart ------------------------------
// No approvals: an extension applies at once. The real API's rules, in small.

const findDeposit = (ref: string) => state.deposits.find((d) => d.reference_id === ref);
const noDeposit = () => problem(404, "security_not_found", "Security not found");

function listDeposits({ query }: Ctx): Response {
  const limit = Math.min(Number(query.get("limit") ?? 100), 1000);
  const offset = query.get("cursor") ? Number(atob(query.get("cursor")!)) : 0;
  const items = state.deposits.slice(offset, offset + limit).map(summary);
  const next = offset + limit < state.deposits.length ? btoa(String(offset + limit)) : null;
  return json(200, { items, total: state.deposits.length, next_cursor: next });
}

const depositResponse = (status: number, deposit: Stored) =>
  json(
    status,
    {
      ...summary(deposit),
      is_active: true,
      created_at: deposit.created_at,
      updated_at: deposit.updated_at,
      paidoff_pending: false,
    },
    { ETag: etag(deposit.row_version) },
  );

function readDeposit({ params }: Ctx): Response {
  const deposit = findDeposit(params[0]!);
  return deposit ? depositResponse(200, deposit) : noDeposit();
}

function patchDeposit({ params, body, ifMatch }: Ctx): Response {
  const deposit = findDeposit(params[0]!);
  if (!deposit) return noDeposit();
  const stale = checkVersion(ifMatch, deposit.row_version);
  if (stale) return stale;
  const change = body as SecurityPatch;
  if (change.status === "Paidoff" || (change.amount != null && change.amount < 0))
    return problem(422, "validation_failed", "The request is not valid");
  touch(deposit, normalise(change));
  return depositResponse(200, deposit);
}

function deleteDeposit({ params, ifMatch }: Ctx): Response {
  const deposit = findDeposit(params[0]!);
  if (!deposit) return noDeposit();
  const stale = checkVersion(ifMatch, deposit.row_version);
  if (stale) return stale;
  state.deposits.splice(state.deposits.indexOf(deposit), 1);
  state.deleted.add(deposit.reference_id);
  return new Response(null, { status: 204 });
}

/** `D2026_12_1`: the next free number in the giving month, not zero-padded. */
function mintDepositId(givingDate: string): string {
  const prefix = `D${givingDate.slice(0, 7).replace("-", "_")}_`;
  const used = [...state.deposits.map((d) => d.reference_id), ...state.deleted]
    .filter((id) => id.startsWith(prefix))
    .map((id) => Number(id.slice(prefix.length)));
  return `${prefix}${Math.max(0, ...used) + 1}`;
}

function insertDeposit(input: SecurityCreate, referenceId = mintDepositId(input.giving_date)): Stored {
  const now = new Date().toISOString();
  const normal = normalise(input);
  const deposit: Stored = {
    reference_id: referenceId,
    borrower_name: normal.borrower_name,
    borrower_group: normal.borrower_group,
    depositor_name: normal.depositor_name,
    depositor_group: normal.depositor_group ?? null,
    amount: input.amount,
    giving_date: input.giving_date,
    due_period: input.due_period ?? null,
    due_date: input.due_date ?? null,
    status: "Active",
    row_version: 1,
    created_at: now,
    updated_at: now,
  };
  state.deposits.unshift(deposit);
  return deposit;
}

function createDeposit({ body }: Ctx): Response {
  const input = body as SecurityCreate;
  if (!input.borrower_name || !input.borrower_group || !input.depositor_name || input.amount < 0) {
    return problem(422, "validation_failed", "The request is not valid");
  }
  return depositResponse(201, insertDeposit(input));
}

function exportDeposits(): Response {
  const csv = toCsv(IMPORT_COLUMNS, state.deposits as unknown as Record<string, unknown>[]);
  return new Response(csv, {
    status: 200,
    headers: { "Content-Type": "text/csv", "Content-Disposition": 'attachment; filename="deposits.csv"' },
  });
}

/** Borrower, depositor, amount, giving date and due date all equal. */
const twinKey = (row: Stored) =>
  JSON.stringify([row.borrower_name, row.depositor_name, row.amount, row.giving_date, row.due_date]);

function matches(): Response {
  const securities = new Set(state.securities.map(twinKey));
  const deposits = new Set(state.deposits.map(twinKey));
  return json(200, {
    securities: state.securities.filter((l) => deposits.has(twinKey(l))).map((l) => l.reference_id),
    deposits: state.deposits.filter((d) => securities.has(twinKey(d))).map((d) => d.reference_id),
  });
}

/** A few deposits to start with: two are twins of securities, the rest are their own. */
function seedDeposits(): void {
  for (const n of [1, 3]) insertDeposit({ ...state.securities[n]! });
  for (let n = 1; n <= 10; n += 1) {
    const like = state.securities[n * 5]!;
    insertDeposit({ ...like, amount: like.amount + 1_000 * n });
  }
}

// ---- Saved report setups (Q239) ----------------------------------------------------------------

/** Two made-up setups, so the one-file demo has one to choose. */
function seedSetups(): void {
  const common = { interest_rate: "12", tds: true };
  state.setups = [
    {
      ...common,
      setup_id: 1,
      list_name: "deposits",
      name: "Quarterly, 12%",
      mode: "Daily",
      commission_rate: "0.15",
      commission_per: "month",
      period: 90,
      unit: "days",
    },
    {
      ...common,
      setup_id: 2,
      list_name: "securities",
      name: "Three months, 12%",
      mode: "Monthly",
      commission_rate: "1",
      commission_per: "year",
      period: 3,
      unit: "months",
    },
  ];
}

function saveSetup({ body }: Ctx): Response {
  const { replace, ...typed } = body as ReportSetup & { replace?: boolean };
  const name = typed.name.trim().replace(/\s+/g, " ");
  if (!name) return problem(422, "validation_failed", "The request is not valid");
  const same = state.setups.find((s) => s.list_name === typed.list_name && s.name.toLowerCase() === name.toLowerCase());
  if (same && !replace) return problem(409, "setup_exists", "A setup with this name is already saved");
  const saved: ReportSetup = {
    ...typed,
    name,
    setup_id: same?.setup_id ?? Math.max(0, ...state.setups.map((s) => s.setup_id)) + 1,
  };
  state.setups = [...state.setups.filter((s) => s !== same), saved].sort((a, b) => a.name.localeCompare(b.name));
  return json(201, saved);
}

function removeSetup({ params }: Ctx): Response {
  const id = Number(params[0]);
  if (!state.setups.some((s) => s.setup_id === id)) return problem(404, "not_found", "Not found");
  state.setups = state.setups.filter((s) => s.setup_id !== id);
  return new Response(null, { status: 204 });
}

// ---- People and PANs (Q215 to Q217). Reading a sheet is the real server's: here it answers 422. ----

/** Made-up PANs for the first people in the list, so the one-file demo has one to show. */
function seedPans(): void {
  ["anil iyer", "anil kumar", "anil menon", "anil nair"].forEach((name, i) =>
    state.pans.set(panKey(name), { id: i + 1, pan: `ABCP${name[5]!.toUpperCase()}000${i + 1}Z`, version: 1 }),
  );
}

/** Only the last two characters (Q237), as the server does. */
const maskPan = (pan: string) => "x".repeat(pan.length - 2) + pan.slice(-2);
const panKey = (name: string) => name.trim().replace(/\s+/g, " ").toLowerCase();

function listPeople(): Response {
  const people = new Map<string, Person>();
  for (const list of ["securities", "deposits"] as const)
    for (const row of state[list].filter((r) => !isArchived(r)))
      for (const role of ["borrower", "depositor"] as const) {
        const name = row[`${role}_name`];
        const held = state.pans.get(panKey(name));
        const person = people.get(panKey(name)) ?? {
          name,
          roles: [],
          lists: [],
          person_id: held?.id ?? null,
          pan_masked: held ? maskPan(held.pan) : null,
          row_version: held?.version ?? null,
        };
        if (!person.roles.includes(role)) person.roles.push(role);
        if (!person.lists.includes(list)) person.lists.push(list);
        people.set(panKey(name), person);
      }
  for (const [key, held] of state.pans)
    // added by hand, in neither list (Q226)
    if (!people.has(key))
      people.set(key, {
        name: key,
        roles: [],
        lists: [],
        person_id: held.id,
        pan_masked: maskPan(held.pan),
        row_version: held.version,
      });
  return json(200, { items: [...people.values()].sort((a, b) => a.name.localeCompare(b.name)) });
}

const panEvent = (name: string | null, action: PanEvent["action"], by_role: Role) =>
  state.panEvents.unshift({ at: new Date().toISOString(), name, action, by_role });

function savePan({ body, role }: Ctx): Response {
  const pan = String(body?.pan ?? "")
    .replace(/\s/g, "")
    .toUpperCase();
  if (!/^[A-Z]{5}\d{4}[A-Z]$/.test(pan))
    return problem(422, "validation_failed", "The request is not valid", {
      errors: [{ loc: ["body", "pan"], code: "pan_invalid" }],
    });
  const key = panKey(String(body.name));
  const held = state.pans.get(key);
  if ((held?.version ?? null) !== (body.row_version ?? null)) return problem(409, "edit_conflict", "Edited first");
  if (!body.allow_shared && [...state.pans].some(([k, p]) => k !== key && p.pan === pan))
    return problem(409, "pan_used_by_other", "Another person has the same PAN");
  const next = { id: held?.id ?? state.panEvents.length + 1, pan, version: (held?.version ?? 0) + 1 };
  state.pans.set(key, next);
  panEvent(String(body.name), held ? "changed" : "added", role);
  return json(200, { person_id: next.id, row_version: next.version });
}

function addPerson({ body, role }: Ctx): Response {
  if (state.pans.has(panKey(String(body?.name))))
    return problem(409, "person_exists", "This person is already in the list");
  return savePan({ body: { ...body, row_version: null }, role } as unknown as Ctx);
}

function panAction(action: "revealed" | "removed") {
  return ({ params, ifMatch, role }: Ctx): Response => {
    const found = [...state.pans].find(([, p]) => p.id === Number(params[0]));
    if (!found) return problem(404, "not_found", "Not found");
    const [key, held] = found;
    if (action === "revealed") {
      panEvent(key, action, role);
      return json(200, { pan: held.pan });
    }
    const stale = checkVersion(ifMatch, held.version);
    if (stale) return stale;
    state.pans.delete(key);
    panEvent(null, action, role);
    return new Response(null, { status: 204 });
  };
}

// ---- Routes ------------------------------------------------------------------------------------

const ROUTES: Route[] = [
  ["GET", /^\/api\/deposits$/, null, listDeposits],
  ["POST", /^\/api\/deposits$/, "security.write", createDeposit],
  ["GET", /^\/api\/deposits\/export$/, "export", exportDeposits],
  ["GET", /^\/api\/deposits\/matches$/, null, matches],
  ["GET", /^\/api\/deposits\/([^/]+)$/, null, readDeposit],
  ["PATCH", /^\/api\/deposits\/([^/]+)$/, "security.write", patchDeposit],
  ["DELETE", /^\/api\/deposits\/([^/]+)$/, "security.delete", deleteDeposit],
  ["POST", /^\/api\/deposits\/extend$/, "security.write", extendDeposits],
  ["POST", /^\/api\/deposits\/([^/]+)\/paid-off$/, "report.write", markDepositPaidOff],
  ["GET", /^\/api\/securities$/, null, listPage],
  ["POST", /^\/api\/securities$/, "security.write", createSecurity],
  ["GET", /^\/api\/securities\/export$/, "export", exportSecurities],
  ["POST", /^\/api\/securities\/bulk-delete$/, "security.bulk", bulkDelete],
  ["POST", /^\/api\/securities\/extend$/, "security.write", extendSecurities],
  ["GET", /^\/api\/securities\/([^/]+)$/, null, readSecurity],
  ["PATCH", /^\/api\/securities\/([^/]+)$/, "security.write", patchSecurity],
  ["DELETE", /^\/api\/securities\/([^/]+)$/, "security.delete", deleteSecurity],
  ["POST", /^\/api\/securities\/([^/]+)\/paid-off$/, "report.write", markPaidOff],
  ["GET", /^\/api\/people$/, null, listPeople],
  ["GET", /^\/api\/people\/pan-events$/, "pan.write", () => json(200, { items: state.panEvents })],
  ["POST", /^\/api\/people$/, "pan.add", addPerson],
  ["PUT", /^\/api\/people\/pan$/, "pan.add", savePan],
  ["POST", /^\/api\/people\/(\d+)\/pan\/reveal$/, "pan.show", panAction("revealed")],
  ["DELETE", /^\/api\/people\/(\d+)\/pan$/, "pan.write", panAction("removed")],
  ["POST", /^\/api\/people\/pan-imports$/, "pan.write", () => problem(422, "validation_failed", "Not in the demo")],
  ["GET", /^\/api\/reports$/, null, listReports],
  ["DELETE", /^\/api\/reports\/([^/]+)$/, "approval.decide", deleteReport],
  ["GET", /^\/api\/approvals$/, null, listApprovals],
  ["GET", /^\/api\/approvals\/([^/]+)$/, null, readApproval],
  ["POST", /^\/api\/approvals\/([^/]+)\/approve$/, "approval.decide", approve],
  ["POST", /^\/api\/approvals\/([^/]+)\/reject$/, "approval.decide", reject],
  ["POST", /^\/api\/approvals\/([^/]+)\/revert$/, "approval.decide", revert],
  ["POST", /^\/api\/calculations$/, "report.write", calculate],
  ["POST", /^\/api\/reports$/, "report.write", generateReport],
  ["PUT", /^\/api\/reports\/([^/]+)\/records$/, "report.write", saveRecords],
  ["POST", /^\/api\/imports$/, "import", createImport],
  ["POST", /^\/api\/imports\/([^/]+)\/commit$/, "import", commitImport],
  ["DELETE", /^\/api\/imports\/([^/]+)$/, "import", cancelImport],
  ["GET", /^\/api\/report-setups$/, null, () => json(200, { items: state.setups })],
  ["POST", /^\/api\/report-setups$/, "report.write", saveSetup],
  ["DELETE", /^\/api\/report-setups\/(\d+)$/, "report.write", removeSetup],
  ["GET", /^\/api\/me\/preferences$/, null, readPreferences],
  ["PUT", /^\/api\/me\/preferences$/, "preferences", putPreferences],
  ["POST", /^\/api\/admin\/statuses\/recompute$/, "admin.recompute", recompute],
  ["POST", /^\/api\/agent\/turns\/([^/]+)\/feedback$/, "feedback", rateTurn],
];

// ---- Responses ---------------------------------------------------------------------------------

function json(status: number, body: unknown, headers: Record<string, string> = {}): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json", ...headers } });
}

function problem(status: number, code: string, title: string, extra: Record<string, unknown> = {}): Response {
  return new Response(JSON.stringify({ type: "about:blank", title, status, code, ...extra }), {
    status,
    headers: { "Content-Type": "application/problem+json" },
  });
}

resetMock();

/** Blob.text() where the browser has it; a FileReader elsewhere. */
async function readText(file: Blob): Promise<string> {
  return typeof file.text === "function" ? file.text() : new Response(file).text();
}
