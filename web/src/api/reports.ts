// The report routes this requirement adds or uses: the calculator, report generation, and the batch
// save of a modify. The batch route is proposed (an API follow-up after wave 3b); the others are in
// the snapshot, with `records` naming the loans (the calculation route's version of that is a guess).
import { etagOf, requestJson } from "./client";
import type { CalculationResponse, CalculatorBody, ReportDetail, RowEdit } from "./types";

export function calculate(body: CalculatorBody): Promise<CalculationResponse> {
  return requestJson<CalculationResponse>("/api/calculations", { method: "POST", body });
}

/** A new pending report, worked out by the server from the ledger. */
export function sendForApproval(body: CalculatorBody): Promise<{ report_id: string; status: "pending" }> {
  return requestJson("/api/reports", { method: "POST", body });
}

/** All rows or none, one transaction. If-Match is the report's version. */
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
