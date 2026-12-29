// The owner's security record and the AI service's key (Q246, Q247). The key is sent once and is
// never in an answer.
import { request, requestJson } from "./client";
import type { components } from "./schema";

type Schemas = components["schemas"];
export type Activity = Schemas["ActivityResponse"];
export type ActivityItem = Schemas["ActivityItem"];
export type AskKeyStatus = Schemas["AskKeyStatus"];

export function getActivity(): Promise<Activity> {
  return requestJson<Activity>("/api/security/activity");
}
export function getAskKeyStatus(): Promise<AskKeyStatus> {
  return requestJson<AskKeyStatus>("/api/security/ask-key");
}
export async function saveAskKey(api_key: string): Promise<void> {
  await request("/api/security/ask-key", { method: "PUT", body: { api_key } });
}
export async function removeAskKey(): Promise<void> {
  await request("/api/security/ask-key", { method: "DELETE" });
}
