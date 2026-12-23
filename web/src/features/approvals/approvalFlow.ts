// What an approval action's refusal means for the screen. Pure, so the conflict flow is tested
// without a browser: the 409 codes are the ones W-A's route returns (wave-3/INSIGHTS.md).
import { ApiError } from "@/api/client";
import type { ApprovalConflicts, ReportList, ReportMode, ReportRecord } from "@/api/types";
import { formatDate } from "@/lib/utils";

export type ApprovalOutcome =
  | { kind: "conflicts"; conflicts: ApprovalConflicts; canForce: boolean }
  | { kind: "stale" }
  | { kind: "refused"; message: string }
  | { kind: "unreachable" };

const REFUSAL_TEXT: Record<string, string> = {
  not_pending: "This report is no longer pending, so it cannot be decided again.",
  not_approved: "Only an approved report can be reverted.",
  paidoff_not_undoable: "A paid-off report cannot be reverted.",
  unrecognized_report_mode: "This kind of report cannot be reverted.",
  changed_since_approval: "A security changed after the approval, so the revert would overwrite it.",
  forbidden: "Only an owner can approve, reject or revert (403).",
  if_match_required: "The request carried no version, so the server would not take it (428).",
  not_found: "This report is no longer in the queue.",
};

/** `securities_not_active`: a paid-off security blocks the approval and `force` does not help. */
export function interpretApprovalError(error: unknown): ApprovalOutcome {
  if (!(error instanceof ApiError)) return { kind: "unreachable" };
  if (error.code === "approval_conflicts" && error.conflicts) {
    return { kind: "conflicts", conflicts: error.conflicts, canForce: true };
  }
  if (error.code === "securities_not_active" && error.conflicts) {
    return { kind: "conflicts", conflicts: error.conflicts, canForce: false };
  }
  if (error.code === "edit_conflict") return { kind: "stale" };
  return { kind: "refused", message: REFUSAL_TEXT[error.code] ?? `The server refused it (${error.code}).` };
}

/** One plain line per conflict: reference ids and report ids only, as the API sends them. */
export function conflictLines(conflicts: ApprovalConflicts, noun = "Security"): string[] {
  const lines: string[] = [];
  for (const shared of conflicts.shared_with_pending ?? []) {
    lines.push(`${noun} ${shared.reference_id} is also in pending report ${shared.report_ids.join(", ")}.`);
  }
  for (const ref of conflicts.deleted_reference_ids ?? []) lines.push(`${noun} ${ref} was deleted.`);
  for (const ref of conflicts.inactive_reference_ids ?? []) lines.push(`${noun} ${ref} is paid off and archived.`);
  for (const ref of conflicts.changed_reference_ids ?? []) lines.push(`${noun} ${ref} changed after the request.`);
  return lines;
}

export const MODE_LABEL: Record<ReportMode, string> = {
  Monthly: "Extend",
  Daily: "Extend (daily)",
  Both: "Extend (both)",
  Paidoff: "Paid off",
  Create: "Create",
  Update: "Update",
  Delete: "Delete",
  Replace: "Import replace",
};

/** A deposits interest report is figures only: an extend report's rows carry a new due date. */
export const isInterestOnly = (
  mode: ReportMode,
  list: ReportList,
  records: readonly Pick<ReportRecord, "post_extension_due_date">[] = [],
): boolean =>
  list === "deposits" && mode !== "Paidoff" && mode !== "Replace" && !records.some((r) => r.post_extension_due_date);

/** What a report is, in the queue and the history. The queue has no rows, so a deposits report of
 *  dates reads "Deposits (monthly)" there; its page, with the rows, tells the two apart. */
export function reportLabel(
  mode: ReportMode,
  list: ReportList,
  records?: readonly Pick<ReportRecord, "post_extension_due_date">[],
): string {
  if (list !== "deposits") return MODE_LABEL[mode];
  if (mode === "Paidoff" || mode === "Replace") return `Deposits: ${MODE_LABEL[mode]}`;
  if (!records) return `Deposits (${mode.toLowerCase()})`;
  return isInterestOnly(mode, list, records)
    ? `Deposits interest (${mode.toLowerCase()})`
    : `Deposits: ${MODE_LABEL[mode]}`;
}

/** What a report row will do, in words. */
export function describeChange(mode: ReportMode, record: ReportRecord): string {
  switch (mode) {
    case "Delete":
      return "Delete the security";
    case "Paidoff":
      return `Paid off on ${formatDate(record.paidoff_date)} at ${record.interest_rate}%`;
    case "Replace":
      return "Replace with the file's values";
    case "Monthly":
    case "Daily":
    case "Both":
      return `Extend by ${record.extension_period} ${record.extension_period_unit} to ${formatDate(record.post_extension_due_date)}`;
    default:
      return mode;
  }
}
