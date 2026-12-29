import { etagOf, request, requestJson } from "./client";
import type { ApiReportStatus, ApprovalSummary, Page, ReportDetail } from "./types";

const BASE = "/api/approvals";

const MAX_PAGES = 20; // 100 a page: the queue is read to the end, up to 2,000 reports

/** The queue for one status (the API's default is pending), every page of it. */
export async function listApprovals(status?: ApiReportStatus): Promise<ApprovalSummary[]> {
  const items: ApprovalSummary[] = [];
  let cursor: string | null = null;
  for (let page = 0; page < MAX_PAGES; page += 1) {
    const query = new URLSearchParams({ limit: "100" });
    if (status) query.set("status", status);
    if (cursor) query.set("cursor", cursor);
    const answer: Page<ApprovalSummary> = await requestJson<Page<ApprovalSummary>>(`${BASE}?${query}`);
    items.push(...answer.items);
    cursor = answer.next_cursor ?? null;
    if (!cursor) break;
  }
  return items;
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
  // The server always names the three kinds of conflict; an empty one was not overridden.
  const overridden = Object.values(body.overridden ?? {}).some((found) => Object.keys(found ?? {}).length > 0);
  return { status: body.status, overridden };
}
