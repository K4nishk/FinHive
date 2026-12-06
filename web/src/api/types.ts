// Types come from wave 3's OpenAPI snapshot (`npm run gen:api` writes schema.d.ts from
// src/api/openapi.json, a copy of tests/api/openapi.json in the stacked tree), so they cannot drift
// (decision Q31). The snapshot is W-I's (26 paths, import included). Only the agent feedback body
// is typed by hand below, and marked as a guess.
import type { components } from "./schema";

type Schemas = components["schemas"];

export type Role = Schemas["Role"];

/** Stored loan statuses (domain/value_objects/status.py: LoanStatus). */
export const LOAN_STATUSES = ["Active", "Overdue", "Pending", "Paidoff"] as const;
export type LoanStatus = Schemas["LoanStatus"];

/** A list item. `row_version` is the edit token: the ETag is `"v<row_version>"` (wave 3, W0). */
export type Loan = Schemas["LoanSummary"];
export type LoanDetail = Schemas["LoanDetail"];
export type LoanCreate = Schemas["LoanCreateRequest"];

/** The fields a cell edit may change (a subset of LoanPatchRequest the grid exposes). */
export type LoanPatch = Partial<
  Pick<
    Loan,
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

export type StatusColour = Schemas["StatusColour"];
export type StatusColours = Schemas["StatusColours"];
export type Preferences = Schemas["PreferencesResponse"];
export type PreferencesBody = Schemas["PreferencesBody"];

// ---- The import routes (wave 3, lane W-I, commit 2a8a36a; now in src/api/openapi.json). ---------

export type ImportMessageCode = Schemas["ImportMessageCode"];
/** One thing about one row (or the whole file): a code, a line (the header is 1) and our field name. */
export type ImportItem = Schemas["ImportItem"];
export type ImportPreview = Schemas["ImportPreview"];
/** The 201 of `POST /api/imports` (multipart, one `file` part). Nothing is written yet. */
export type ImportCreated = Schemas["ImportCreated"];
/** 201 of `/commit`: every row that passed was added. */
export type ImportCommitApplied = Schemas["ImportCommitApplied"];
/** 202 of `/commit`: new rows added; rows that replace a loan wait in ONE approval. */
export type ImportCommitAccepted = Schemas["ImportCommitAccepted"];
export type ImportCommitResult = (ImportCommitApplied & { report_id: null }) | ImportCommitAccepted;

// ---- Agent feedback (W-F). The route is in the brief; this is its body (FeedbackRequest). ------

export type Rating = "up" | "down";
export const FEEDBACK_NOTE_MAX = 1000;
export interface FeedbackRequest {
  rating: Rating;
  note?: string | null;
}

// ---- Modify, the Reports tab and printing (wave-4/REQ_APPROVALS_MODIFY.md). Guesses, not in the snapshot. ----

export type ReportUnit = Schemas["ExtensionPeriodUnit"];
export type CalculationResponse = Schemas["CalculationResponse"];
export type CalculationLine = Schemas["CalculationLineDTO"];
export type GenerateReportRequest = Schemas["GenerateReportRequest"];

/** What a row said before the first modify. Kept until the report is decided (Q70). A guess: not in the schema yet. */
export interface ChangedFrom {
  extension_period: number;
  extension_period_unit: ReportUnit;
  tds_flag: boolean;
  commission_rate: string;
  post_extension_due_date: string | null;
}

export type ReportRow = ReportRecord & { changed_from?: ChangedFrom | null };

/** The report as the Approvals detail returns it, plus the "who and when" the requirement adds (a schema addition). */
export type ReportDetail = Omit<ApprovalDetail, "records"> & {
  records: ReportRow[];
  created_by?: string | null;
  modified_by?: string | null;
  modified_at?: string | null;
  approved_by?: string | null;
  approved_at?: string | null;
};

/** One row of the batch save: the three cells Modify opens; the commission rate is locked and sent as it was entered. */
export interface RowEdit {
  record_id: number;
  extension_period: number;
  extension_period_unit: ReportUnit;
  tds_flag: boolean;
  commission_rate: string;
}

/** The calculator's request: the loans picked, and the unit per row in Both mode. */
export interface CalculatorBody {
  mode: "Monthly" | "Daily" | "Both";
  interest_rate: string;
  commission_rate: string;
  extension_period: number;
  extension_period_unit: ReportUnit;
  tds_flag: boolean;
  records: { reference_id: string; extension_period_unit?: ReportUnit | null }[];
}
