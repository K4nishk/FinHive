// Types come from wave 3's OpenAPI snapshot (`npm run gen:api` writes schema.d.ts from
// src/api/openapi.json, a copy of tests/api/openapi.json in the stacked tree), so they cannot drift
// (decision Q31). The snapshot is W-I's (26 paths, import included). Only the agent feedback body
// is typed by hand below, and marked as a guess.
import type { components } from "./schema";

type Schemas = components["schemas"];

export type Role = Schemas["Role"];

/** Stored security statuses (domain/value_objects/status.py: SecurityStatus). */
export const SECURITY_STATUSES = ["Active", "Overdue", "Pending", "Paidoff"] as const;
export type SecurityStatus = Schemas["SecurityStatus"];

/** A list item. `row_version` is the edit token: the ETag is `"v<row_version>"` (wave 3, W0). */
export type Security = Schemas["SecuritySummary"];
export type SecurityDetail = Schemas["SecurityDetail"];
export type SecurityCreate = Schemas["SecurityCreateRequest"];
export type Matches = Schemas["MatchesResponse"];
export type ImportTarget = Schemas["ImportCreated"]["target"];

/** The fields a cell edit may change (a subset of SecurityPatchRequest the grid exposes). */
export type SecurityPatch = Partial<
  Pick<
    Security,
    "borrower_name" | "borrower_group" | "depositor_name" | "depositor_group" | "amount" | "status" | "due_date"
  >
>;

/** Every list response (api/models/common.py: Page). `next_cursor` is opaque. */
export type Page<T> = { items: T[]; total?: number | null; next_cursor?: string | null };

/** Every error body (RFC 9457). Clients branch on `code`; `detail` never holds a name or an amount. */
export type Problem = Schemas["Problem"];
export type ApprovalProblem = Schemas["ApprovalProblem"];
export type ApprovalConflicts = Schemas["ApprovalConflicts"];

/** The 202 a queueing route returns: a report waiting in the approval queue. */
export type PendingApproval = Schemas["PendingApproval"];

export type ExtendRequest = Schemas["ExtendRequest"];
export type PaidOffRequest = Schemas["PaidOffRequest"];

export type ApprovalSummary = Schemas["ApprovalSummary"];
export type ApprovalDetail = Schemas["ApprovalResponse"];
export type ReportRecord = Schemas["ReportRecordDTO"];
export type ApiReportStatus = Schemas["ApiReportStatus"];
export const REPORT_STATUSES: readonly ApiReportStatus[] = ["pending", "approved", "rejected", "reverted"];

/** The report kinds; `Replace` is the import's (W-I). */
export type ReportMode = Schemas["CalculationMode"];

export type ReportSetup = Schemas["SetupResponse"];
export type ReportSetupBody = Schemas["SetupSaveRequest"];

export type StatusColour = Schemas["StatusColour"];
export type StatusColours = Schemas["StatusColours"];
export type Preferences = Schemas["PreferencesResponse"];
export type PreferencesBody = Schemas["PreferencesBody"];

// ---- The import routes (wave 3, lane W-I, commit 2a8a36a; now in src/api/openapi.json). ---------

export type ImportMessageCode = Schemas["ImportMessageCode"];
/** One thing about one row (or the whole file): a code, a line (the header is 1) and our field name. */
export type ImportItem = Schemas["ImportItem"];
export type ImportWarning = Schemas["ImportWarning"];
export type ImportPreview = Schemas["ImportPreview"];
/** The 201 of `POST /api/imports` (multipart, one `file` part). Nothing is written yet. */
export type ImportCreated = Schemas["ImportCreated"];
/** 201 of `/commit`: every row that passed was added. */
export type ImportCommitApplied = Schemas["ImportCommitApplied"];
/** 202 of `/commit`: new rows added; rows that replace a security wait in ONE approval. */
export type ImportCommitAccepted = Schemas["ImportCommitAccepted"];
export type ImportCommitResult = (ImportCommitApplied & { report_id: null }) | ImportCommitAccepted;

// ---- Ask FinHive on the web (lane ASK-WEB, Q197). All from the snapshot. ----

/** `GET /api/agent/status`: whether Ask FinHive has a key here. */
export type AskStatus = Schemas["AskStatusResponse"];
/** `POST /api/agent/turns`: the answer, and a change Ask FinHive drafted (still PENDING) in `proposal`. */
export type AskResponse = Schemas["AskResponse"];
/** The longest question the route takes (`MAX_PROMPT_CHARS`); a longer one is a 422. */
export const ASK_QUESTION_MAX = 2000;
/** The change Ask FinHive drafted: the approval the Approvals tab lists. `row_version` is the If-Match. */
export type AskProposal = NonNullable<AskResponse["proposal"]>;

// ---- People and PANs (Q215 to Q217). A full PAN is only ever in `PanRevealed`. ----

export type Person = Schemas["PersonResponse"];
export type PanEvent = Schemas["PanEventResponse"];
export type PanSaveBody = Schemas["PanSaveRequest"];
export type PanImportPreview = Schemas["PanImportPreview"];
export type PanImportRow = Schemas["PanRowResponse"];
export type PanImportDone = Schemas["PanImportDone"];

// ---- Agent feedback (W-F). The route is in the brief; this is its body (FeedbackRequest). ------

export type Rating = "up" | "down";
export const FEEDBACK_NOTE_MAX = 1000;
export interface FeedbackRequest {
  rating: Rating;
  note?: string | null;
}

// ---- Modify, the Reports tab and printing (wave-4/REQ_APPROVALS_MODIFY.md). All from the snapshot. ----

/** Which list a report is made from; it decides the sums and the columns. */
export type ReportList = Schemas["ReportList"];
export type ReportUnit = Schemas["ExtensionPeriodUnit"];
/** The calculator's request: filters pick the active securities, `overrides` give a security its own unit (Both mode). */
export type CalculatorBody = Schemas["CalculationRequest"];
export type CalculationResponse = Schemas["CalculationResponse"];
export type CalculationLine = Schemas["CalculationLineDTO"];
export type RowOverride = Schemas["RowOverride"];
/** `POST /api/reports`: the securities to put in the report (reference ids, each with its own unit in Both mode). */
export type GenerateBody = Schemas["GenerateReportRequest"];
export type ReportSummary = Schemas["ReportSummary"];
export type ReportListStatus = Schemas["ReportListStatus"];

/** A row of a report as the API sends it. `original_*` is what it said before its first Modify (Q70). */
export type ReportRow = ReportRecord;

/**
 * The report as `GET /api/approvals/{id}` returns it. Who modified or decided it is a ROLE, never an
 * email or a user id (Q98): `modified_by_role`, `modified_at`, `decided_by_role`.
 */
export type ReportDetail = ApprovalDetail;

/** One row of the batch save: Period, Unit and TDS. The rates are never sent (Q78: the API answers 422). */
export type RowEdit = Schemas["RecordSaveRow"];
