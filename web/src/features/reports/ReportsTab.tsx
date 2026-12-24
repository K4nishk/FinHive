// The Reports tab (rule 13, Q72). Top: the calculator (ReportCalculator). Bottom: a history of every
// report (GET /api/reports) with a status filter; open one read-only, and print it.
import { useInfiniteQuery } from "@tanstack/react-query";
import { ArrowLeft, Printer } from "lucide-react";
import { useState } from "react";
import { listReports } from "@/api/reports";
import { REPORT_STATUSES, type ApiReportStatus, type ReportListStatus } from "@/api/types";
import { can } from "@/auth/permissions";
import { useRole } from "@/auth/role";
import { Button } from "@/components/ui/button";
import { reportLabel } from "@/features/approvals/approvalFlow";
import { approvalsKey, useApproval } from "@/features/approvals/useApprovals";
import { countOf, type PickedRows } from "@/features/securities/ledger";
import { navigate, printPathOf } from "@/lib/route";
import { cn, formatDate, formatWhen } from "@/lib/utils";
import { ReportCalculator } from "./ReportCalculator";
import { ReportLifecycle } from "./ReportLifecycle";
import { ReportTable } from "./ReportTable";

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

export function ReportsTab({
  onOpenApprovals,
  picked = null,
  onClearPicked,
}: {
  onOpenApprovals?: () => void;
  /** Rows ticked on the Securities tab. They stand in for the filters. */
  picked?: PickedRows | null;
  onClearPicked?: () => void;
}) {
  const { role } = useRole();
  const canMake = can(role, "report.write");

  // The history.
  const [filter, setFilter] = useState<ReportListStatus>("all");
  const [openId, setOpenId] = useState<string | null>(null);
  const history = useInfiniteQuery({
    queryKey: [...approvalsKey, "history", filter],
    queryFn: ({ pageParam }) => listReports(filter, pageParam),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor ?? null,
  });
  const items = history.data?.pages.flatMap((p) => p.items) ?? [];
  const detail = useApproval(openId);

  return (
    <section className="flex h-full min-h-0 flex-col gap-6 overflow-y-auto p-4">
      {canMake ? (
        <ReportCalculator onOpenApprovals={onOpenApprovals} picked={picked} onClearPicked={onClearPicked} />
      ) : (
        <p className="text-sm text-muted-foreground">
          Only an owner or a bookkeeper can make a report. The history below is read-only.
        </p>
      )}

      <div className="flex min-h-0 flex-col gap-3" aria-label="History" role="group">
        <h2 className="text-base font-semibold">History</h2>
        {openId ? (
          <div className="flex min-h-0 flex-col gap-3">
            <div className="flex flex-wrap items-center gap-2">
              <Button variant="ghost" size="sm" onClick={() => setOpenId(null)}>
                <ArrowLeft /> Back to the list
              </Button>
              <h3 className="text-sm font-semibold">{openId}</h3>
              {detail.data ? (
                <span className={cn("chip", STATUS_CLASS[detail.data.status])}>{STATUS_LABEL[detail.data.status]}</span>
              ) : null}
              <span className="text-xs text-muted-foreground">Read-only</span>
              <Button
                className="ml-auto"
                variant="outline"
                size="sm"
                onClick={() => navigate(printPathOf(openId))}
                disabled={!detail.data}
              >
                <Printer /> Print
              </Button>
            </div>
            {detail.data ? (
              <>
                <ReportLifecycle report={detail.data} onDeleted={() => setOpenId(null)} />
                {detail.data.modified_by_role && detail.data.modified_at ? (
                  <p className="text-sm">
                    Modified by {detail.data.modified_by_role}, {formatWhen(detail.data.modified_at)}
                  </p>
                ) : null}
                <div className="flex max-h-[28rem] min-h-0 flex-col">
                  <ReportTable records={detail.data.records} list={detail.data.list_name} label={`Rows of ${openId}`} />
                </div>
              </>
            ) : detail.isError ? (
              <p role="alert" className="text-sm text-destructive">
                This report could not be loaded.
              </p>
            ) : (
              <p className="text-sm text-muted-foreground">Loading the report…</p>
            )}
          </div>
        ) : (
          <>
            <div className="flex flex-wrap gap-1" role="tablist" aria-label="History status">
              {(["all", ...REPORT_STATUSES] as const).map((s) => (
                <Button
                  key={s}
                  size="sm"
                  variant={filter === s ? "default" : "outline"}
                  role="tab"
                  aria-selected={filter === s}
                  onClick={() => setFilter(s)}
                >
                  {s === "all" ? "All" : STATUS_LABEL[s]}
                </Button>
              ))}
            </div>
            <ul className="flex flex-col gap-2">
              {history.isPending ? <li className="text-sm text-muted-foreground">Loading reports…</li> : null}
              {history.isError ? <li className="text-sm text-destructive">The history could not be loaded.</li> : null}
              {history.isSuccess && items.length === 0 ? (
                <li className="text-sm text-muted-foreground">No {filter === "all" ? "" : filter} reports.</li>
              ) : null}
              {items.map((item) => (
                <li key={item.report_id}>
                  <button
                    onClick={() => setOpenId(item.report_id)}
                    className="flex w-full flex-wrap items-center justify-between gap-2 rounded-md border border-border p-3 text-left text-sm hover:bg-muted"
                  >
                    <span className="font-medium">{item.report_id}</span>
                    <span className="text-xs text-muted-foreground">
                      {reportLabel(item.mode, item.list_name, item.moves_due_dates)} ·{" "}
                      {countOf(item.record_count, item.list_name)} · {formatDate(item.created_at.slice(0, 10))}
                    </span>
                    <span className={cn("chip", STATUS_CLASS[item.status])}>{STATUS_LABEL[item.status]}</span>
                  </button>
                </li>
              ))}
            </ul>
            {history.hasNextPage ? (
              <div>
                <Button
                  variant="outline"
                  size="sm"
                  disabled={history.isFetchingNextPage}
                  onClick={() => void history.fetchNextPage()}
                >
                  Load more
                </Button>
              </div>
            ) : null}
          </>
        )}
      </div>
    </section>
  );
}
