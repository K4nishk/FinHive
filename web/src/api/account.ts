import { etagOf, request, requestJson } from "./client";
import type { FeedbackRequest, Preferences, PreferencesBody } from "./types";

export function getPreferences(): Promise<Preferences> {
  return requestJson<Preferences>("/api/me/preferences");
}

/** PUT replaces the whole row. The first PUT names `If-Match: "v0"`. */
export function putPreferences(current: Pick<Preferences, "row_version">, body: PreferencesBody): Promise<Preferences> {
  return requestJson<Preferences>("/api/me/preferences", { method: "PUT", body, ifMatch: etagOf(current.row_version) });
}

/** Owner only. */
export function recomputeStatuses(): Promise<{ changed: number }> {
  return requestJson<{ changed: number }>("/api/admin/statuses/recompute", { method: "POST" });
}

/** 204. Only an answered turn of your own can be rated; anything else is a 404. */
export async function rateTurn(turnId: string, body: FeedbackRequest): Promise<void> {
  await request(`/api/agent/turns/${encodeURIComponent(turnId)}/feedback`, { method: "POST", body });
}
