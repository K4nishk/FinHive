// The report routes this screen uses: the calculator, report generation, the history, and the batch
// save of a modify. Every shape is from the OpenAPI snapshot (src/api/openapi.json).
import { etagOf, request, requestJson } from "./client";
import type {
  CalculationResponse,
  CalculatorBody,
  GenerateBody,
  Page,
  ReportDetail,
  ReportListStatus,
  ReportSetup,
  ReportSetupBody,
  ReportSummary,
  RowEdit,
} from "./types";

/** Nothing is stored. Period is 1 to 999 here: a same-day row (0) only exists on a pending report's row. */
export function calculate(body: CalculatorBody): Promise<CalculationResponse> {
  return requestJson<CalculationResponse>("/api/calculations", { method: "POST", body });
}

/** A new pending report; the server works the amounts out again from the ledger. */
export function sendForApproval(body: GenerateBody): Promise<{ report_id: string }> {
  return requestJson("/api/reports", { method: "POST", body });
}

/** One page of the history, newest first. `all` lists every status. */
export function listReports(
  status: ReportListStatus,
  cursor?: string | null,
  signal?: AbortSignal,
): Promise<Page<ReportSummary>> {
  const query = new URLSearchParams({ status, limit: "50" });
  if (cursor) query.set("cursor", cursor);
  return requestJson<Page<ReportSummary>>(`/api/reports?${query}`, { signal });
}

/** All rows or none, one transaction. If-Match is the report's version. The answer is the report as the Approvals read gives it. */
export function saveModifications(
  report: Pick<ReportDetail, "report_id" | "row_version">,
  rows: RowEdit[],
): Promise<ReportDetail> {
  return requestJson<ReportDetail>(`/api/reports/${encodeURIComponent(report.report_id)}/records`, {
    method: "PUT",
    body: { rows },
    ifMatch: etagOf(report.row_version),
  });
}

/** The saved report setups of both lists, by name (Q239). Everybody on the ledger shares them. */
export const listSetups = async (): Promise<ReportSetup[]> =>
  (await requestJson<{ items: ReportSetup[] }>("/api/report-setups")).items;

/** 409 `setup_exists` when the name is taken in that list and `replace` is not set. */
export const saveSetup = (body: ReportSetupBody): Promise<ReportSetup> =>
  requestJson("/api/report-setups", { method: "POST", body });

export async function removeSetup(id: number): Promise<void> {
  await request(`/api/report-setups/${id}`, { method: "DELETE" });
}
