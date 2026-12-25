// "Who may write what" (ARD v2.1.0 section 8; wave-3/WAVE_3_PLAN.md). One table, read by the
// screens (to hide a control) and by the mock server (to answer 403). The server is the real
// gate; hiding is courtesy.
import type { Role } from "@/api/types";

/** `yes` happens at once; `202` goes to the approval queue; `403` is refused. */
export type Outcome = "yes" | "202" | "403";

export const ACTIONS = [
  "security.write", // create, edit, extend one security
  "security.delete", // delete one security (Q44: the bookkeeper too)
  "security.bulk", // bulk delete, bulk extend, import that replaces securities
  "import", // upload, preview, commit, cancel
  "report.write", // generate a report, edit its rows (paid-off requests are reports)
  "approval.decide", // approve, reject, revert
  "pan.add", // add a person with a PAN, or a first PAN (Q226: owner and bookkeeper)
  "pan.show", // show one full PAN; each time is recorded (Q237: owner and bookkeeper)
  "pan.write", // change, remove and import PANs (Q217: the owner only)
  "export",
  "preferences", // own preferences
  "feedback", // own feedback
  "admin.recompute", // recompute statuses
] as const;
export type Action = (typeof ACTIONS)[number];

export const WRITE_TABLE: Record<Action, Record<Role, Outcome>> = {
  "security.write": { owner: "yes", bookkeeper: "yes", viewer: "403" },
  "security.delete": { owner: "yes", bookkeeper: "yes", viewer: "403" },
  "security.bulk": { owner: "202", bookkeeper: "202", viewer: "403" },
  import: { owner: "yes", bookkeeper: "yes", viewer: "403" },
  "report.write": { owner: "yes", bookkeeper: "yes", viewer: "403" },
  "approval.decide": { owner: "yes", bookkeeper: "403", viewer: "403" },
  "pan.add": { owner: "yes", bookkeeper: "yes", viewer: "403" },
  "pan.show": { owner: "yes", bookkeeper: "yes", viewer: "403" },
  "pan.write": { owner: "yes", bookkeeper: "403", viewer: "403" },
  export: { owner: "yes", bookkeeper: "yes", viewer: "yes" },
  preferences: { owner: "yes", bookkeeper: "yes", viewer: "yes" },
  feedback: { owner: "yes", bookkeeper: "yes", viewer: "yes" },
  "admin.recompute": { owner: "yes", bookkeeper: "403", viewer: "403" },
};

export function outcomeFor(role: Role, action: Action): Outcome {
  return WRITE_TABLE[action][role];
}

/** True when the role may make the call at all (a 202 counts: it is accepted). */
export function can(role: Role, action: Action): boolean {
  return outcomeFor(role, action) !== "403";
}
