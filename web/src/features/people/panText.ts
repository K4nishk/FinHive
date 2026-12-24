// The words of the People screen, and the one file it makes. Pure, so they are tested without a browser.
import { ApiError } from "@/api/client";
import type { PanImportRow } from "@/api/types";
import { messageText } from "@/features/imports/importPreview";

/** Why a row of the sheet waits for the owner. */
export function reasonText(row: PanImportRow): string {
  return row.reasons
    .map((reason) => {
      switch (reason) {
        case "wrong_format":
          return "This is not a PAN (5 letters, 4 digits, 1 letter). Correct it in the file.";
        case "near_name":
          return `The name is close to "${row.person}". Tick it if this is the same person.`;
        case "differs_from_saved":
          return `Replaces the saved PAN ${row.saved_masked}.`;
        case "two_pans_for_one_name":
          return "The file has two PANs for this name. Tick one, or neither.";
        case "pan_used_by_other":
          return "Another person has the same PAN.";
      }
    })
    .join(" ");
}

export function panErrorText(error: unknown): string {
  if (!(error instanceof ApiError)) return "The server could not be reached. Nothing was saved.";
  const code = error.errors[0]?.code;
  if (error.code === "edit_conflict") return "Someone changed this PAN first. The latest is shown.";
  if (error.code === "ledger_changed") return "The lists changed since the preview. Choose the file again.";
  if (error.code === "person_exists") return "This person is already in the list.";
  if (code === "name_required") return "Type a name.";
  if (error.code === "pan_used_by_other") return "Another person has the same PAN.";
  if (code === "pan_invalid") return "A PAN is 5 letters, 4 digits and 1 letter.";
  if (code === "one_pan_per_person") return "Two ticked rows are for the same person. Tick one of them.";
  if (error.status === 403) return "Only the owner can do this.";
  if (error.status === 404) return "That is no longer there. Nothing was saved.";
  if (error.status === 413) return "That file is over 5 MB, the most an import accepts.";
  if (error.status === 429) return "Too many tries at once. Wait a minute, then try again.";
  if (code === "header_missing_required") return "The first line of the file must name a Party and a PAN column.";
  if (error.status === 422 && code) return messageText(code);
  return "That did not work. Nothing was saved.";
}

/** The names in neither list, as a CSV: names only (Q216). A cell that Excel would run is made text, also
 *  after a `;`, where an Excel with `;` as its separator starts a new cell (as the server's export does). */
export function namesCsv(names: string[]): string {
  const cell = (name: string) => `"${name.replace(/(^|[;\r\n])(?=[=+\-@\t\r])/g, "$1'").replaceAll('"', '""')}"`;
  return ["Party", ...names.map(cell)].join("\r\n") + "\r\n";
}
