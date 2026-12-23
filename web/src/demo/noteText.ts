// Presenter notes: for the owner who is showing the app, never for the client. Per screen, what is
// REAL (the wave 3 contract the screen follows) and what is MOCKED or GUESSED. Shown only when the
// owner switches "Presenter notes" on.
export interface PresenterNote {
  real: string;
  mocked: string;
}

export const PRESENTER_NOTES: Record<string, PresenterNote> = {
  securities: {
    real: 'Follows wave 3: GET /api/securities paged by cursor; a cell edit is PATCH /api/securities/{id} with If-Match "v<row_version>" (missing 428, stale 409); bulk delete is 202 with a report; extend is 200 for one security today and 202 for several; paid off is 201 with a report; archived securities refuse writes (409).',
    mocked:
      'Extend here already follows Q74 (one security also goes to approval as a report, 202; the real API changes after wave 3b), and its dialog always asks Commission % beside Interest %, Period, Unit and TDS (Q73, corrected by Q77: commission does not depend on TDS). The 600 securities, the 220 ms delay, and "Simulate someone else\'s edit" are made up. Archived is read as status Paidoff. Dates are read-only here, a guess.',
  },
  approvals: {
    real: "Follows wave 3: owner-only approve, reject and revert, each with If-Match on the report version; 409 approval_conflicts lists shared securities and `force: true` approves anyway; a paid-off security blocks it; a rejected report keeps its rows.",
    mocked:
      "The starting queue (two reports sharing one security) is seeded. The list shows the report version and security ids, which the real list may not carry yet. Modify is planned (Q63 to Q71): today only W-C's single-row PATCH /api/reports/{id}/records/{record_id} exists (If-Match, period 1 to 999), so Save changes, a batch route with If-Match on the report, period 0, \"Modified by\" and the Both relabel are all stand-in. Print (Q76) is the desktop's Print/PDF today; the web print view is planned, and page numbers need a browser that supports page margin boxes.",
  },
  reports: {
    real: "Real today: the formulas (interest = amount x rate x period / 1200 for months or / 36000 for days (a day is 1/30 of a month); TDS 10% of interest; cheque = interest less TDS; rounded half up to paise), POST /api/calculations and POST /api/reports (W-L), and the desktop's Print/PDF of a report. Today's real API extends one security at once (200); Q74 makes it a report (202) after wave 3b.",
    mocked:
      'Planned, not built: period 0 (Same day, Q67), the batch save of a report\'s rows, "Modified by" on the report, one-security extend as a report (Q74), and printing from the web (Q76). Picking securities by id in the calculator is a guess: the real routes filter by name and group.',
  },
  import: {
    real: "Follows lane W-I (commit 2a8a36a, built, not yet reviewed): multipart POST /api/imports gives counts plus problems as code, line and field; commit is 201, or 202 when rows replace securities (one Replace report); 409 ledger_changed; cancel is 204; 5 MiB cap.",
    mocked:
      "The checks run in the page, read from W-I's code, not run against it. Which row gets which code is faithful; the paise rule and the 30-minute expiry are not enforced. XLSX is not mocked.",
  },
  export: {
    real: "Follows wave 3: GET /api/securities/export?format=csv, written by the server with the formula guard (a leading ' on = + - @ tab and return).",
    mocked:
      "The page shows the text because a framed page cannot download. XLSX exists on the server and is not mocked.",
  },
  preferences: {
    real: 'Follows wave 3: GET and PUT /api/me/preferences; the first save sends If-Match "v0"; a status colour is a background, a text colour and bold.',
    mocked:
      "Guesses: a saved colour applies in both themes, bold means weight 600 or 400, and a person with no saved row is treated as a default, not as a choice of dark.",
  },
  admin: {
    real: "Follows wave 3: POST /api/admin/statuses/recompute, owner only, answers how many securities changed.",
    mocked: "The rule here (past due is Overdue, else Active) is the stand-in's own.",
  },
  ask: {
    real: "Feedback follows wave 3: POST /api/agent/turns/{id}/feedback with a rating and a note of up to 1,000 characters; only answered turns can be rated.",
    mocked:
      "Asking is not an API route. Five canned questions are answered from the mock ledger; one is declined on purpose.",
  },
};
