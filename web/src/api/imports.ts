// The import routes as W-I built them (lane-wi commit 2a8a36a, src/api/openapi.json):
//   POST   /api/imports?target=       multipart, one `file` part (.csv or .xlsx, up to 5 MiB) -> 201 ImportCreated
//   `target` is the list the file fills (Q209); a commit that names the other one is a 409.
//   POST   /api/imports/{id}/commit   -> 201 ImportCommitApplied, or 202 ImportCommitAccepted (replacements wait)
//   DELETE /api/imports/{id}          -> 204
// Errors: 403 forbidden (viewer), 404 (not yours, or expired), 409 ledger_changed, 413, 415, 422
// validation_failed with `errors: [{loc, code}]`, 429 too_many_previews.
import { request } from "./client";
import type { ImportCommitResult, ImportCreated, ImportTarget } from "./types";

export async function createImport(
  file: Blob,
  filename: string,
  target: ImportTarget = "securities",
): Promise<ImportCreated> {
  const form = new FormData();
  form.append("file", file, filename);
  const response = await request(`/api/imports?target=${target}`, { method: "POST", form });
  return (await response.json()) as ImportCreated;
}

export async function commitImport(importId: string, target?: ImportTarget): Promise<ImportCommitResult> {
  const query = target ? `?target=${target}` : ""; // the server goes where the preview went either way
  const response = await request(`/api/imports/${encodeURIComponent(importId)}/commit${query}`, { method: "POST" });
  const body = await response.json();
  return response.status === 202 ? body : { ...body, report_id: null };
}

export async function cancelImport(importId: string): Promise<void> {
  await request(`/api/imports/${encodeURIComponent(importId)}`, { method: "DELETE" });
}
