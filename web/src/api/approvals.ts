import { etagOf, request, requestJson } from "./client";
import type { ApiReportStatus, ApprovalSummary, Page, ReportDetail } from "./types";

const BASE = "/api/approvals";

export async function listApprovals(status?: ApiReportStatus): Promise<ApprovalSummary[]> {
  const query = status ? `?status=${status}` : "";
  return (await requestJson<Page<ApprovalSummary>>(`${BASE}${query}`)).items;
}

export function getApproval(reportId: string): Promise<ReportDetail> {
  return requestJson<ReportDetail>(`${BASE}/${encodeURIComponent(reportId)}`);
}

export type ApprovalAction = "approve" | "reject" | "revert";

/** Owner only. If-Match carries the report's row_version; `force` approves past the conflicts. */
export async function actOnApproval(
  report: Pick<ApprovalSummary, "report_id" | "row_version">,
  action: ApprovalAction,
  options: { force?: boolean } = {},
): Promise<{ status: ApiReportStatus; overridden: boolean }> {
  const response = await request(`${BASE}/${encodeURIComponent(report.report_id)}/${action}`, {
    method: "POST",
    ifMatch: etagOf(report.row_version),
    body: action === "approve" && options.force ? { force: true } : undefined,
  });
  const body = (await response.json()) as { status: ApiReportStatus; overridden?: unknown };
  return { status: body.status, overridden: body.overridden != null };
}
