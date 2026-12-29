import { DEMO_DELETED_ID } from "@/api/mockSeed";
import { toCsv } from "@/lib/csv";
import { IMPORT_COLUMNS } from "./importPreview";

const DEMO_NAMES = ["arjun mehta", "farah khan", "gopal das", "isha bose", "jatin gill", "leela joshi", "mohan pillai"];

/** One row for every verdict, refusal code and note, built from the securities on screen. */
export function buildSampleCsv(refs: { active: string; archived: string; deleted?: string }): string {
  const row = (over: Record<string, string>): Record<string, string> => ({
    reference_id: "",
    borrower_name: "sample borrower",
    borrower_group: "bg1",
    depositor_name: "sample depositor",
    depositor_group: "dg1",
    amount: "50000",
    giving_date: "2026-11-01",
    due_date: "",
    status: "",
    ...over,
  });
  const rows = [
    row({ borrower_name: "new, id assigned by the server" }), // new
    row({ reference_id: "2026_11_901", borrower_name: "new, id named in the file" }), // new
    row({ reference_id: refs.active, borrower_name: "replaces an active security" }), // replaces: goes to approval
    row({ reference_id: refs.archived, borrower_name: "names a paid-off security" }), // security_not_active
    row({ reference_id: refs.deleted ?? DEMO_DELETED_ID, borrower_name: "reuses a deleted id" }), // reference_id_retired
    row({ reference_id: "SECURITY-7", borrower_name: "id in the old form" }), // new + legacy_reference_id note
    row({ borrower_name: "" }), // required_blank
    row({ amount: "fifty thousand" }), // amount_not_number
    row({ amount: "500.75" }), // amount_has_paise
    row({ giving_date: "2026-02-30" }), // date_unreadable
    row({ reference_id: refs.active, borrower_name: "names the same id twice" }), // reference_id_repeated
    row({ amount: "9999999999999" }), // value_out_of_range
    row({ giving_date: "", borrower_name: "no giving date" }), // new + giving_date_blank note
    row({ borrower_name: '=HYPERLINK("http://example.test","click")' }), // new; the export guard shows on it
  ];
  if (__DEMO_FILE__) {
    // The names above explain each row to a developer; the client sees them on a report.
    rows.forEach((r, i) => {
      if (r.borrower_name) r.borrower_name = DEMO_NAMES[i % DEMO_NAMES.length]!;
      r.depositor_name = "meera shah";
    });
  }
  return toCsv(IMPORT_COLUMNS, rows);
}
