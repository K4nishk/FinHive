import { useQuery } from "@tanstack/react-query";
import { getApproval, listApprovals } from "@/api/approvals";
import type { ApiReportStatus, ReportList } from "@/api/types";

export const approvalsKey = ["approvals"] as const;

export function useApprovalList(status: ApiReportStatus) {
  return useQuery({ queryKey: [...approvalsKey, "list", status], queryFn: () => listApprovals(status) });
}

export function useApproval(reportId: string | null) {
  return useQuery({
    queryKey: [...approvalsKey, "detail", reportId],
    queryFn: () => getApproval(reportId!),
    enabled: reportId !== null,
  });
}

/** One list's rows named by a pending report: those grid rows show "awaiting approval". */
export function useAwaitingRefs(list: ReportList) {
  return useQuery({
    queryKey: [...approvalsKey, "awaiting", list],
    queryFn: async (): Promise<ReadonlySet<string>> => {
      const pending = (await listApprovals("pending")).filter((p) => p.list_name === list);
      const details = await Promise.all(pending.map((p) => getApproval(p.report_id)));
      return new Set(details.flatMap((d) => d.records.flatMap((r) => (r.reference_id ? [r.reference_id] : []))));
    },
  });
}
