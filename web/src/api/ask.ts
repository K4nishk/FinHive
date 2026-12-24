// Ask FinHive on the real API (lane ASK-WEB, Q197). A question gets an answer and, when it asked for
// a change, a PROPOSAL: the change waits as a pending approval and nothing in the ledger has moved.
// A role that could make the same change by hand can confirm it (Q197a); cancelling rejects it.
import { etagOf, request, requestJson } from "./client";
import type { AskProposal, AskResponse, AskStatus } from "./types";

const BASE = "/api/agent/turns";

export function getAskStatus(): Promise<AskStatus> {
  return requestJson<AskStatus>("/api/agent/status");
}

export function askQuestion(question: string): Promise<AskResponse> {
  return requestJson<AskResponse>(BASE, { method: "POST", body: { question } });
}

/** The result of confirming or cancelling: the report's new status (`approved` or `rejected`). */
export async function decideProposal(
  turnId: string,
  proposal: Pick<AskProposal, "row_version">,
  action: "confirm" | "cancel",
): Promise<"approved" | "rejected"> {
  const response = await request(`${BASE}/${encodeURIComponent(turnId)}/${action}`, {
    method: "POST",
    ifMatch: etagOf(proposal.row_version),
  });
  const body = (await response.json()) as { status: "approved" | "rejected" };
  return body.status;
}
