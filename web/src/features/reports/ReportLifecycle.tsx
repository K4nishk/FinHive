// A report's lifecycle on the Approvals view and in the Reports history (wave 4, lane DEL; Q117 to
// Q123): how long until the server deletes it, and the owner's Delete for a decided report. One
// component, mounted with one line on each screen. Every value is a React text node.
//   - pending: "Expires in 89 d" (under a day: "Expires in 5 h");
//   - rejected: "Deletes in 6 d 4 h";
//   - approved and reverted: "Deletes in 5 mo" while 30 days or more remain, then "Deletes in 6 d 4 h".
//   Red in the last 7 days. No Keep button. The server is the gate: it refuses a bookkeeper or a
//   viewer (403) and a pending report (409 `reject_first`); hiding the button is courtesy.
import { useQueryClient, type InfiniteData } from "@tanstack/react-query";
import { Trash2 } from "lucide-react";
import { useEffect, useState } from "react";
import { toast } from "sonner";
import { ApiError, etagOf, request, SESSION_UNAVAILABLE } from "@/api/client";
import type { ApiReportStatus, ApprovalSummary, Page, ReportSummary } from "@/api/types";
import { can } from "@/auth/permissions";
import { useRole } from "@/auth/role";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/dialog";
import { approvalsKey } from "@/features/approvals/useApprovals";
import { cn } from "@/lib/utils";

const HOUR = 3_600_000;
const DAY = 24 * HOUR;
const RED_BELOW = 7 * DAY;
const MONTHS_FROM = 30 * DAY;

type Lifecycle = Pick<ReportSummary, "report_id" | "status" | "row_version" | "expires_at">;

// The ledger's calendar is India's (Asia/Kolkata, UTC+05:30, no daylight saving), as the server
// counts: 02:00 IST on 1 Mar is still 28 Feb in UTC, and its months run from 1 Mar.
const IST_OFFSET = 5.5 * HOUR;

/** `start` plus `months` calendar months on India's calendar, clamped to the month's end (31 Aug + 6 = 28 Feb), as the server counts. */
export function addMonthsIst(start: Date, months: number): Date {
  const local = new Date(start.getTime() + IST_OFFSET); // its UTC fields read as IST wall time
  const day = local.getUTCDate();
  local.setUTCDate(1);
  local.setUTCMonth(local.getUTCMonth() + months);
  const last = new Date(Date.UTC(local.getUTCFullYear(), local.getUTCMonth() + 1, 0)).getUTCDate();
  local.setUTCDate(Math.min(day, last));
  return new Date(local.getTime() - IST_OFFSET);
}

/** Whole calendar months from `now` to `end` (at least 1: it is only asked with 30 days or more left). */
function wholeMonths(now: Date, end: Date): number {
  let months = 0;
  while (addMonthsIst(now, months + 1).getTime() <= end.getTime()) months += 1;
  return Math.max(months, 1);
}

function daysHours(ms: number): string {
  const days = Math.floor(ms / DAY);
  const hours = Math.floor((ms % DAY) / HOUR);
  if (days === 0) return hours === 0 ? "under 1 h" : `${hours} h`;
  return `${days} d ${hours} h`;
}

/** The countdown line, or null when the report has no expiry. `urgent` is the last 7 days (shown red). */
export function countdown(
  status: ApiReportStatus,
  expiresAt: string | null | undefined,
  now: number,
): { text: string; urgent: boolean } | null {
  if (!expiresAt) return null;
  const end = new Date(expiresAt);
  if (Number.isNaN(end.getTime())) return null;
  const left = Math.max(0, end.getTime() - now);
  const urgent = left < RED_BELOW;
  if (status === "pending") {
    if (left >= DAY) return { text: `Expires in ${Math.floor(left / DAY)} d`, urgent };
    const hours = Math.floor(left / HOUR);
    return { text: hours === 0 ? "Expires in under 1 h" : `Expires in ${hours} h`, urgent };
  }
  if (status !== "rejected" && left >= MONTHS_FROM) {
    return { text: `Deletes in ${wholeMonths(new Date(now), end)} mo`, urgent };
  }
  return { text: `Deletes in ${daysHours(left)}`, urgent };
}

/** The confirm wording, word for word (Q120). */
export function deleteQuestion(report: Pick<ReportSummary, "report_id" | "status">): string {
  return report.status === "approved"
    ? `Delete report ${report.report_id}? Loans keep their new dates. Undo goes away here and on the desktop. This can't be undone.`
    : `Delete report ${report.report_id}? This can't be undone.`;
}

/** Owner only, a decided report only. If-Match is the report's version. 204 on success. */
export async function deleteReport(report: Pick<ReportSummary, "report_id" | "row_version">): Promise<void> {
  await request(`/api/reports/${encodeURIComponent(report.report_id)}`, {
    method: "DELETE",
    ifMatch: etagOf(report.row_version),
  });
}

/** What a refused delete says. Nothing was deleted in any of these. */
export function deleteRefusal(error: unknown, reportId: string): string {
  if (!(error instanceof ApiError)) return "The server could not be reached. Nothing was deleted.";
  if (error.code === SESSION_UNAVAILABLE) return "Could not renew the sign-in. Nothing was deleted. Try again.";
  if (error.code === "reject_first") return `${reportId} is pending. Reject it first, then delete it.`;
  if (error.code === "edit_conflict" || error.status === 412)
    return `${reportId} changed since you opened it. The latest version is shown. Nothing was deleted.`;
  if (error.status === 404) return `${reportId} is already gone.`;
  if (error.status === 403) return "Only an owner can delete a report.";
  return `${reportId} was not deleted (${error.code}).`;
}

/** Ticks once a minute, so the countdown moves without a reload. */
function useNow(fixed?: number): number {
  const [now, setNow] = useState(() => fixed ?? Date.now());
  useEffect(() => {
    if (fixed !== undefined) return;
    const timer = window.setInterval(() => setNow(Date.now()), 60_000);
    return () => window.clearInterval(timer);
  }, [fixed]);
  return fixed ?? now;
}

export function ReportLifecycle({
  report,
  onDeleted,
  now: fixedNow,
}: {
  report: Lifecycle;
  /** Called after the report is gone, so the screen can close it. */
  onDeleted?: () => void;
  /** Tests only: a fixed "now" in ms. */
  now?: number;
}) {
  const { role } = useRole();
  const client = useQueryClient();
  const now = useNow(fixedNow);
  const [asking, setAsking] = useState(false);
  const [busy, setBusy] = useState(false);
  const line = countdown(report.status, report.expires_at, now);
  const canDelete = can(role, "approval.decide") && report.status !== "pending";

  /** Takes the report out of every cached list and its detail, so it leaves the screen at once. */
  function forget(reportId: string) {
    client.setQueriesData<ApprovalSummary[]>({ queryKey: [...approvalsKey, "list"] }, (old) =>
      Array.isArray(old) ? old.filter((r) => r.report_id !== reportId) : old,
    );
    client.setQueriesData<InfiniteData<Page<ReportSummary>>>({ queryKey: [...approvalsKey, "history"] }, (old) =>
      old?.pages
        ? { ...old, pages: old.pages.map((p) => ({ ...p, items: p.items.filter((r) => r.report_id !== reportId) })) }
        : old,
    );
    client.removeQueries({ queryKey: [...approvalsKey, "detail", reportId] });
  }

  async function confirmDelete() {
    setAsking(false);
    setBusy(true);
    const reportId = report.report_id;
    try {
      await deleteReport(report);
      forget(reportId);
      onDeleted?.();
      toast.success(`${reportId} deleted.`);
    } catch (error) {
      if (error instanceof ApiError && error.status === 404) {
        forget(reportId);
        onDeleted?.();
      }
      toast.error(deleteRefusal(error, reportId));
    } finally {
      setBusy(false);
      await client.invalidateQueries({ queryKey: approvalsKey });
    }
  }

  if (!line && !canDelete) return null;
  return (
    <div className="flex flex-wrap items-center gap-2 text-sm" data-testid="report-lifecycle">
      {line ? (
        <span
          className={cn(line.urgent ? "font-medium text-destructive" : "text-muted-foreground")}
          data-urgent={line.urgent ? "true" : undefined}
        >
          {line.text}
        </span>
      ) : null}
      {canDelete ? (
        <Button variant="outline" size="sm" className="ml-auto" disabled={busy} onClick={() => setAsking(true)}>
          <Trash2 /> Delete
        </Button>
      ) : null}
      <ConfirmDialog
        open={asking}
        onOpenChange={(open) => setAsking(open)}
        title="Delete this report?"
        description={deleteQuestion(report)}
        confirmLabel="Delete"
        destructive
        onConfirm={() => void confirmDelete()}
      />
    </div>
  );
}
