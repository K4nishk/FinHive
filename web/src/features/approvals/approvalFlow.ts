// What an approval action's refusal means for the screen. Pure, so the conflict flow is tested
// without a browser: the 409 codes are the ones W-A's route returns (wave-3/INSIGHTS.md).
import { ApiError } from "@/api/client";
import type { ApprovalConflicts, ReportList, ReportMode, ReportRecord } from "@/api/types";
import { ledgerOf } from "@/features/securities/ledger";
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
  forbidden: "Only an owner can approve, reject or revert (403).",
  if_match_required: "The request carried no version, so the server would not take it (428).",
  not_found: "This report is no longer in the queue.",
};

/** `securities_not_active`: a paid-off security blocks the approval and `force` does not help. */
export function interpretApprovalError(error: unknown, list: ReportList = "securities"): ApprovalOutcome {
  if (!(error instanceof ApiError)) return { kind: "unreachable" };
  if (error.code === "approval_conflicts" && error.conflicts) {
    return { kind: "conflicts", conflicts: error.conflicts, canForce: true };
  }
  if (error.code === "securities_not_active" && error.conflicts) {
    return { kind: "conflicts", conflicts: error.conflicts, canForce: false };
  }
  if (error.code === "edit_conflict") return { kind: "stale" };
  if (error.code === "changed_since_approval") {
    const { noun } = ledgerOf(list);
    return { kind: "refused", message: `A ${noun} changed after the approval, so the revert would overwrite it.` };
  }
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

/** A deposits interest report is figures only: an extension moves due dates (`moves_due_dates`). */
export const isInterestOnly = (mode: ReportMode, list: ReportList, movesDueDates = false): boolean =>
  list === "deposits" && (mode === "Monthly" || mode === "Daily" || mode === "Both") && !movesDueDates;

/** What a report is: the same words in the queue, the history and on its page. */
export function reportLabel(mode: ReportMode, list: ReportList, movesDueDates = false): string {
  if (list !== "deposits") return MODE_LABEL[mode];
  return isInterestOnly(mode, list, movesDueDates)
    ? `Deposits interest (${mode.toLowerCase()})`
    : `Deposits: ${MODE_LABEL[mode]}`;
}

/** What a report row will do, in words. */
export function describeChange(mode: ReportMode, record: ReportRecord, list: ReportList = "securities"): string {
  switch (mode) {
    case "Delete":
      return `Delete the ${ledgerOf(list).noun}`;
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
