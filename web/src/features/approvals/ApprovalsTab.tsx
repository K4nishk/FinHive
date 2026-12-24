// The Approvals view (owner decides; the bookkeeper and viewer can read). The queue on one side, a
// report's rows on the other. Approve, Reject and Revert each ask in the page first. A 409 with
// conflicts shows the list and offers "Approve anyway" (`force: true`). A rejected report keeps
// its rows on screen (Q49).
import { useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, ArrowLeft, Check, Pencil, Printer, RotateCcw, X } from "lucide-react";
import { useRef, useState } from "react";
import { toast } from "sonner";
import { actOnApproval, type ApprovalAction } from "@/api/approvals";
import { ApiError } from "@/api/client";
import { saveModifications } from "@/api/reports";
import { REPORT_STATUSES, type ApiReportStatus, type ApprovalConflicts, type ApprovalSummary } from "@/api/types";
import { can } from "@/auth/permissions";
import { useRole } from "@/auth/role";
import { Button } from "@/components/ui/button";
import { hold, until, useDemoTarget } from "@/demo/bus";
import { ConfirmDialog } from "@/components/ui/dialog";
import { countOf, ledgerOf } from "@/features/securities/ledger";
import { depositsKey, matchesKey, securitiesKey } from "@/features/securities/useSecurities";
import { ReportLifecycle } from "@/features/reports/ReportLifecycle";
import { ReportTable } from "@/features/reports/ReportTable";
import {
  blockingMessage,
  changedRecords,
  editsOf,
  startDraft,
  type Draft,
  type RowDraft as RowDraftT,
} from "@/features/reports/modifyDraft";
import { useRowPreviews } from "@/features/reports/useRowPreviews";
import { navigate, printPathOf } from "@/lib/route";
import { cn, formatDate, formatInr, formatWhen } from "@/lib/utils";
import { conflictLines, describeChange, interpretApprovalError, isInterestOnly, reportLabel } from "./approvalFlow";
import { approvalsKey, useApproval, useApprovalList } from "./useApprovals";

const STATUS_CLASS: Record<ApiReportStatus, string> = {
  pending: "status-pending",
  approved: "status-active",
  rejected: "status-overdue",
  reverted: "status-paidoff",
};

const STATUS_LABEL: Record<ApiReportStatus, string> = {
  pending: "Pending",
  approved: "Approved",
  rejected: "Rejected",
  reverted: "Reverted",
};

interface Asking {
  action: ApprovalAction;
  force: boolean;
}

const COPY: Record<ApprovalAction, { title: string; text: string; label: string; destructive: boolean }> = {
  approve: {
    title: "Approve this report?",
    text: "The securities change as the rows say. A deleted security is gone for good.",
    label: "Approve",
    destructive: false,
  },
  reject: {
    title: "Reject this report?",
    text: "No security changes. The rows stay on this page for reference.",
    label: "Reject",
    destructive: true,
  },
  revert: {
    title: "Revert this report?",
    text: "The securities go back to how they were before the approval.",
    label: "Revert",
    destructive: true,
  },
};

/** A deposits report is figures only: deciding it changes no deposit and moves no due date (Q211). */
const DEPOSITS_TEXT: Record<ApprovalAction, string> = {
  approve: "The figures are locked as they are shown. No deposit changes and no due date moves.",
  reject: "No deposit changes. The rows stay on this page for reference.",
  revert: "The report is marked Reverted. No deposit changes, because the approval changed none.",
};

function confirmText({ action, force }: Asking, interestOnly: boolean, nouns: string): string {
  if (interestOnly)
    return force ? `The conflicts above are overridden. ${DEPOSITS_TEXT.approve}` : DEPOSITS_TEXT[action];
  return force
    ? `The conflicts above are overridden. A ${nouns === "deposits" ? "deposit" : "security"} that was deleted is skipped; the others change as the rows say.`
    : COPY[action].text.replace("securities", nouns).replace("security", nouns === "deposits" ? "deposit" : "security");
}

/** Modify is for Monthly, Daily and Both reports only: never Paid-off (Q102), Create, Update, Delete or Replace. */
const MODIFIABLE: readonly ApprovalSummary["mode"][] = ["Monthly", "Daily", "Both"];
const isRowTable = (mode: ApprovalSummary["mode"]) => MODIFIABLE.includes(mode);

export function ApprovalsTab() {
  const { role } = useRole();
  const canDecide = can(role, "approval.decide");
  const canModify = can(role, "report.write");
  const client = useQueryClient();
  const [status, setStatus] = useState<ApiReportStatus>("pending");
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [asking, setAsking] = useState<Asking | null>(null);
  const [conflict, setConflict] = useState<{ conflicts: ApprovalConflicts; canForce: boolean } | null>(null);
  const [busy, setBusy] = useState(false);
  const [draft, setDraft] = useState<Draft | null>(null); // Modify: unsaved edits, nothing sent yet
  const [saving, setSaving] = useState(false);
  const [stale, setStale] = useState(false);

  const list = useApprovalList(status);
  const detail = useApproval(selectedId);
  const report = detail.data;

  function select(id: string | null) {
    setSelectedId(id);
    setConflict(null);
    setDraft(null);
    setStale(false);
  }

  const blocked = report && draft ? blockingMessage(report.records, draft) : null;
  const changes = report && draft ? changedRecords(report.records, draft).length : 0;
  const unsaved = changes > 0; // Q81: only an unsaved CHANGE holds Approve and Reject back; an open draft with none does not
  const list_name = report?.list_name ?? "securities";
  const previews = useRowPreviews(report?.records ?? [], draft, list_name);

  async function saveDraft() {
    if (!report || !draft) return;
    setSaving(true);
    try {
      const saved = await saveModifications(report, editsOf(report.records, draft));
      client.setQueryData([...approvalsKey, "detail", saved.report_id], saved); // the label the server returns
      setDraft(null);
      setStale(false);
      toast.success(
        `${report.report_id}: ${changes} ${changes === 1 ? "row" : "rows"} saved. It is now a ${saved.mode} report.`,
      );
    } catch (error) {
      if (error instanceof ApiError && error.code === "edit_conflict") setStale(true);
      else if (error instanceof ApiError && error.code === "session_unavailable")
        toast.error("Could not renew the sign-in. Your draft is kept. Try again.");
      else
        toast.error(
          error instanceof ApiError
            ? `Nothing was saved (${error.code}).`
            : "The server could not be reached. Nothing was saved.",
        );
    } finally {
      setSaving(false);
      await client.invalidateQueries({ queryKey: approvalsKey });
    }
  }

  async function decide(summary: ApprovalSummary, { action, force }: Asking) {
    setAsking(null);
    setBusy(true);
    try {
      const result = await actOnApproval(summary, action, { force });
      setConflict(null);
      toast.success(
        action === "approve"
          ? `${summary.report_id} approved${result.overridden ? " past its conflicts" : ""}.`
          : `${summary.report_id} ${action === "reject" ? "rejected" : "reverted"}.`,
      );
    } catch (error) {
      const outcome = interpretApprovalError(error, summary.list_name);
      if (outcome.kind === "conflicts") setConflict(outcome);
      else if (outcome.kind === "stale")
        toast.error("Someone else decided this report first. The latest version is shown.");
      else if (outcome.kind === "refused") toast.error(`${summary.report_id}: ${outcome.message}`);
      else toast.error("The server could not be reached. Nothing changed.");
    } finally {
      setBusy(false);
      await Promise.all([
        client.invalidateQueries({ queryKey: approvalsKey }),
        // A decision can change either list, and with it the matches and the people.
        ...[securitiesKey, depositsKey, matchesKey, ["people"]].map((queryKey) =>
          client.invalidateQueries({ queryKey }),
        ),
      ]);
    }
  }

  // The guided demo's commands: they open a report and press the same buttons a person would.
  const live = useRef({ list: list.data, report, conflict, decide, select, draft, changes, saveDraft });
  live.current = { list: list.data, report, conflict, decide, select, draft, changes, saveDraft };

  async function openConflicting() {
    setStatus("pending");
    // The extension that shares a security with a pending deletion is the story; any overlap will do after it.
    const item = await until(() => {
      const overlapping = live.current.list?.filter(
        (r) => r.status === "pending" && (r.conflict_ref_ids?.length ?? 0) > 0,
      );
      return overlapping?.find((r) => r.mode !== "Delete") ?? overlapping?.[0];
    }, "A request that overlaps another");
    live.current.select(item.report_id);
    return until(() => (live.current.report?.report_id === item.report_id ? live.current.report : null), "The request");
  }

  /** Opens the seven-security report the Reports step sent (pending, seven rows). */
  async function openSevenSecurityReport() {
    setStatus("pending");
    const item = await until(
      () => live.current.list?.find((r) => r.status === "pending" && r.record_count === 7),
      "The seven-security report",
    );
    if (live.current.report?.report_id !== item.report_id) live.current.select(item.report_id);
    return until(() => (live.current.report?.report_id === item.report_id ? live.current.report : null), "The report");
  }

  useDemoTarget(
    "approvals",
    __API_MOCK__
      ? async (command) => {
          if (command === "modifySeven") {
            // Modify three rows: 10 days, 0 days (same day), and TDS ticked (commission stays as entered). Then Save.
            const target = await openSevenSecurityReport();
            await hold(1200);
            if (!live.current.draft) setDraft(startDraft(target.records));
            await until(() => live.current.draft, "The Modify draft");
            await hold(800);
            const [first, second, third] = target.records;
            const patch = (id: number, change: (row: RowDraftT) => RowDraftT) =>
              setDraft((d) => (d ? { ...d, [id]: change(d[id]!) } : d));
            patch(first!.id!, (r) => ({ ...r, period: "10", unit: "days" }));
            await hold(1500);
            patch(second!.id!, (r) => ({ ...r, period: "0" }));
            await hold(1500);
            patch(third!.id!, (r) => ({ ...r, tds: true }));
            await hold(1800);
            await until(() => live.current.changes === 3, "Three changed rows");
            await live.current.saveDraft();
            await until(
              () => live.current.report?.modified_by_role && live.current.report.mode === "Both",
              "The saved changes",
            );
            await hold(1500);
            return;
          }
          if (command === "printModified") {
            const target = await openSevenSecurityReport();
            navigate(printPathOf(target.report_id));
            await hold(4000);
            window.history.back();
            return;
          }
          if (command === "approveModified") {
            const target = await openSevenSecurityReport();
            setAsking({ action: "approve", force: false });
            await hold(2400);
            await live.current.decide(target, { action: "approve", force: false });
            await until(() => live.current.report?.status === "approved", "The approved report");
            return target.records.find((r) => r.extension_period === 0)?.reference_id ?? null;
          }
          if (command !== "approveToConflict" && command !== "approveAnyway")
            throw new Error(`Unknown demo command ${command}`);
          let target = live.current.conflict ? live.current.report : null;
          if (!target) {
            target = await openConflicting();
            await hold(1200);
            setAsking({ action: "approve", force: false });
            await hold(2400);
            await live.current.decide(target!, { action: "approve", force: false });
            await until(() => live.current.conflict, "The overlap warning");
            if (command === "approveToConflict") return;
            await hold(2000);
          } else if (command === "approveToConflict") {
            return;
          }
          setAsking({ action: "approve", force: true });
          await hold(2400);
          await live.current.decide(live.current.report ?? target, { action: "approve", force: true });
          await until(() => live.current.report?.status === "approved", "The approved request");
        }
      : null,
  );

  return (
    <section className="flex h-full min-h-0 flex-col gap-4 p-4 md:flex-row">
      <div className={cn("flex min-h-0 flex-col gap-3 md:w-80 md:shrink-0", selectedId && "hidden md:flex")}>
        <div className="flex flex-wrap gap-1" role="tablist" aria-label="Report status">
          {REPORT_STATUSES.map((s) => (
            <Button
              key={s}
              size="sm"
              variant={status === s ? "default" : "outline"}
              role="tab"
              aria-selected={status === s}
              onClick={() => {
                setStatus(s);
                select(null);
              }}
            >
              {STATUS_LABEL[s]}
            </Button>
          ))}
        </div>
        <ul className="flex min-h-0 flex-1 flex-col gap-2 overflow-y-auto">
          {list.isPending ? <li className="text-sm text-muted-foreground">Loading reports…</li> : null}
          {list.isError ? <li className="text-sm text-destructive">The queue could not be loaded.</li> : null}
          {list.data?.length === 0 ? <li className="text-sm text-muted-foreground">No {status} reports.</li> : null}
          {list.data?.map((item) => (
            <li key={item.report_id}>
              <button
                onClick={() => select(item.report_id)}
                aria-current={selectedId === item.report_id}
                className={cn(
                  "flex w-full flex-col gap-2 rounded-md border border-border p-3 text-left text-sm hover:bg-muted",
                  selectedId === item.report_id && "bg-muted",
                )}
              >
                <span className="flex items-center justify-between gap-2">
                  <span className="font-medium">{item.report_id}</span>
                  <span className={cn("chip", STATUS_CLASS[item.status])}>{STATUS_LABEL[item.status]}</span>
                </span>
                <span className="flex items-center justify-between gap-2 text-xs text-muted-foreground">
                  <span>
                    {reportLabel(item.mode, item.list_name, item.moves_due_dates)} ·{" "}
                    {countOf(item.record_count, item.list_name)}
                  </span>
                  {item.conflict_ref_ids?.length ? (
                    <span className="flex items-center gap-1 text-destructive">
                      <AlertTriangle className="size-3.5" /> {item.conflict_ref_ids.length} shared
                    </span>
                  ) : null}
                </span>
              </button>
            </li>
          ))}
        </ul>
      </div>

      <div className={cn("flex min-h-0 min-w-0 flex-1 flex-col gap-4", !selectedId && "hidden md:flex")}>
        {!selectedId ? (
          <p className="text-sm text-muted-foreground">Pick a report to see its rows.</p>
        ) : detail.isPending ? (
          <p className="text-sm text-muted-foreground">Loading the report…</p>
        ) : detail.isError || !report ? (
          <p className="text-sm text-destructive">This report could not be loaded.</p>
        ) : (
          <>
            <header className="flex flex-wrap items-center gap-2">
              <Button
                variant="ghost"
                size="icon"
                className="md:hidden"
                onClick={() => select(null)}
                aria-label="Back to the queue"
              >
                <ArrowLeft />
              </Button>
              <h2 className="text-base font-semibold">{report.report_id}</h2>
              <span className={cn("chip", STATUS_CLASS[report.status])}>{STATUS_LABEL[report.status]}</span>
              <span className="chip border border-border" aria-label="Report mode">
                {report.mode}
              </span>
              <span className="text-sm text-muted-foreground">
                {reportLabel(report.mode, report.list_name, report.moves_due_dates)} · proposed by{" "}
                {report.actor === "AGENT" ? "the agent" : "a form"} on {formatDate(report.created_at.slice(0, 10))}
              </span>
              <div className="ml-auto flex flex-wrap gap-2">
                {canDecide && report.status === "pending" ? (
                  <>
                    <Button disabled={busy || unsaved} onClick={() => setAsking({ action: "approve", force: false })}>
                      <Check /> Approve
                    </Button>
                    <Button
                      variant="outline"
                      disabled={busy || unsaved}
                      onClick={() => setAsking({ action: "reject", force: false })}
                    >
                      <X /> Reject
                    </Button>
                  </>
                ) : null}
                {canModify && report.status === "pending" && isRowTable(report.mode) ? (
                  <Button
                    variant="outline"
                    disabled={busy || draft !== null}
                    onClick={() => setDraft(startDraft(report.records, report.list_name))}
                  >
                    <Pencil /> Modify
                  </Button>
                ) : null}
                <Button variant="outline" onClick={() => navigate(printPathOf(report.report_id))}>
                  <Printer /> Print
                </Button>
                {canDecide && report.status === "approved" ? (
                  <Button
                    variant="outline"
                    disabled={busy}
                    onClick={() => setAsking({ action: "revert", force: false })}
                  >
                    <RotateCcw /> Revert
                  </Button>
                ) : null}
              </div>
            </header>
            <ReportLifecycle report={report} onDeleted={() => select(null)} />

            {report.modified_by_role && report.modified_at ? (
              <p className="text-sm" data-testid="modified-by">
                Modified by {report.modified_by_role}, {formatWhen(report.modified_at)}
              </p>
            ) : null}
            {!canDecide ? (
              <p className="text-sm text-muted-foreground">Only an owner can approve, reject or revert.</p>
            ) : null}
            {draft ? (
              <div className="flex flex-col gap-2 rounded-md border border-border p-3 text-sm">
                <p className="text-muted-foreground">
                  {report.list_name === "deposits"
                    ? "Editing a draft. Each changed row shows its new amounts now, worked out by the server; nothing is saved until you press Save changes. The interest rate and the commission rate change on their own, both as yearly rates."
                    : "Editing a draft. Each changed row shows its new amounts and dates now, worked out by the server; nothing is saved until you press Save changes. A row's Annual Interest Rate (%) can change; its commission rate follows, because the report's total rate stays the same."}
                </p>
                {blocked ? (
                  <p role="alert" className="text-destructive">
                    {blocked}
                  </p>
                ) : null}
                {stale ? (
                  <p role="alert" className="text-destructive">
                    Someone else changed this report first (edit_conflict). The latest version is loaded and your draft
                    is kept. Check it, then save again.
                  </p>
                ) : null}
                <div className="flex flex-wrap items-center gap-2">
                  <Button disabled={saving || changes === 0 || blocked !== null} onClick={() => void saveDraft()}>
                    Save changes
                  </Button>
                  <Button
                    variant="outline"
                    disabled={saving}
                    onClick={() => {
                      setDraft(null);
                      setStale(false);
                    }}
                  >
                    Cancel
                  </Button>
                  <span className="text-muted-foreground">
                    {changes} {changes === 1 ? "row" : "rows"} changed
                  </span>
                  {__API_MOCK__ ? (
                    <Button
                      variant="ghost"
                      size="sm"
                      className="ml-auto"
                      onClick={() =>
                        void import("@/api/mockServer").then((m) => m.simulateOtherReportEdit(report.report_id))
                      }
                    >
                      Simulate someone else&apos;s edit
                    </Button>
                  ) : null}
                </div>
              </div>
            ) : null}
            {report.status === "rejected" ? (
              <p className="text-sm text-muted-foreground">
                Rejected: no {ledgerOf(report.list_name).noun} changed. The rows are kept (Q49).
              </p>
            ) : null}

            {conflict ? (
              <div role="alert" className="flex flex-col gap-3 rounded-md border border-destructive p-4 text-sm">
                <p className="flex items-center gap-2 font-medium text-destructive">
                  <AlertTriangle className="size-4" /> This report conflicts with something else
                </p>
                <ul className="list-disc pl-5">
                  {conflictLines(conflict.conflicts, ledgerOf(report.list_name).Noun).map((line) => (
                    <li key={line}>{line}</li>
                  ))}
                </ul>
                {conflict.canForce ? (
                  <div>
                    <Button
                      variant="destructive"
                      disabled={busy}
                      onClick={() => setAsking({ action: "approve", force: true })}
                    >
                      Approve anyway
                    </Button>
                  </div>
                ) : (
                  <p className="text-muted-foreground">
                    A paid-off {ledgerOf(report.list_name).noun} blocks this report. Approving anyway does not help.
                  </p>
                )}
              </div>
            ) : null}

            {isRowTable(report.mode) ? (
              <ReportTable
                records={report.records}
                list={report.list_name}
                draft={draft}
                onRow={(id, row) => setDraft((d) => (d ? { ...d, [id]: row } : d))}
                previews={previews}
                label={`Rows of ${report.report_id}`}
              />
            ) : (
              <div className="min-h-0 flex-1 overflow-auto rounded-md border border-border">
                <table className="w-full text-left text-sm">
                  <thead className="sticky top-0 bg-muted text-xs text-muted-foreground">
                    <tr>
                      <th className="p-2 font-medium">Reference</th>
                      <th className="p-2 font-medium">Borrower</th>
                      <th className="p-2 text-right font-medium">Amount</th>
                      <th className="p-2 font-medium">Due on</th>
                      <th className="p-2 font-medium">Change</th>
                    </tr>
                  </thead>
                  <tbody>
                    {report.records.map((record, i) => (
                      <tr key={`${record.reference_id}-${i}`} className="border-t border-border">
                        <td className="whitespace-nowrap p-2">{record.reference_id}</td>
                        <td className="p-2">{record.borrower_name}</td>
                        <td className="whitespace-nowrap p-2 text-right">{formatInr(record.amount)}</td>
                        <td className="whitespace-nowrap p-2">{formatDate(record.due_date)}</td>
                        <td className="p-2">{describeChange(report.mode, record, report.list_name)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </>
        )}
      </div>

      <ConfirmDialog
        open={asking !== null}
        onOpenChange={(open) => (open ? undefined : setAsking(null))}
        title={asking?.force ? "Approve anyway?" : COPY[asking?.action ?? "approve"].title}
        description={confirmText(
          asking ?? { action: "approve", force: false },
          isInterestOnly(report?.mode ?? "Monthly", list_name, report?.moves_due_dates),
          ledgerOf(list_name).nouns,
        )}
        confirmLabel={asking?.force ? "Approve anyway" : COPY[asking?.action ?? "approve"].label}
        destructive={asking?.force || COPY[asking?.action ?? "approve"].destructive}
        onConfirm={() => asking && report && void decide(report, asking)}
      />
    </section>
  );
}
