// The people routes (Q215 to Q217, Q226). Everybody reads the masked list; a bookkeeper may also
// add; the rest is the owner's.
import { etagOf, request, requestJson } from "./client";
import type { PanEvent, PanImportDone, PanImportPreview, PanSaveBody, Person } from "./types";

export const listPeople = async (): Promise<Person[]> => (await requestJson<{ items: Person[] }>("/api/people")).items;

export const listPanEvents = async (): Promise<PanEvent[]> =>
  (await requestJson<{ items: PanEvent[] }>("/api/people/pan-events")).items;

export async function savePan(body: PanSaveBody): Promise<void> {
  await requestJson("/api/people/pan", { method: "PUT", body });
}

export const addPerson = (body: {
  name: string;
  pan: string;
  accept_close: boolean;
  allow_shared: boolean;
}): Promise<{ person_id: number | null; close_name: string | null }> =>
  requestJson("/api/people", { method: "POST", body });

/** The full PAN. The server records who asked before it answers; keep the answer off any cache. */
export const revealPan = async (personId: number): Promise<string> =>
  (await requestJson<{ pan: string }>(`/api/people/${personId}/pan/reveal`, { method: "POST" })).pan;

export async function removePan(personId: number, version: number): Promise<void> {
  await request(`/api/people/${personId}/pan`, { method: "DELETE", ifMatch: etagOf(version) });
}

export async function previewPans(file: Blob, filename: string): Promise<PanImportPreview> {
  const form = new FormData();
  form.append("file", file, filename);
  return (await request("/api/people/pan-imports", { method: "POST", form })).json();
}

export const commitPans = (importId: string, accepted_lines: number[]): Promise<PanImportDone> =>
  requestJson(`/api/people/pan-imports/${encodeURIComponent(importId)}/commit`, {
    method: "POST",
    body: { accepted_lines },
  });

export async function cancelPans(importId: string): Promise<void> {
  await request(`/api/people/pan-imports/${encodeURIComponent(importId)}`, { method: "DELETE" });
}
