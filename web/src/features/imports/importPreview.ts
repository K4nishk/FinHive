// The import preview's rules, as W-I's route answers them (lane-wi 2a8a36a): COUNTS and a list of
// problems (code, line, field), never a verdict per row and never cell text. The mock server runs
// this; the real check runs on the server (R6.3). Which row gets which code is read from W-I's
// import_securities.py; the exact wording of rules the notes do not pin down (paise, ranges) is a guess.
import type { ImportItem, ImportMessageCode, ImportPreview, ImportWarning } from "@/api/types";
import { isIsoDate, todayIso } from "@/lib/dates";

/** The export's columns (the mock's export writes these). */
export const IMPORT_COLUMNS = [
  "reference_id",
  "borrower_name",
  "borrower_group",
  "depositor_name",
  "depositor_group",
  "amount",
  "giving_date",
  "due_date",
  "status",
] as const;

/** W-I's required columns: only these two (REQUIRED_COLUMNS in import_service.py). */
const REQUIRED = ["borrower_name", "amount"] as const;
const FIELDS = [
  "borrower_name",
  "borrower_group",
  "amount",
  "giving_date",
  "depositor_name",
  "depositor_group",
  "due_date",
  "reference_id",
];
const REFERENCE_ID = /^(\d{4})_(\d{2})_(\d{3,})$/;
const MAX_TEXT_LENGTH = 200;
const MAX_AMOUNT = 10 ** 12;
export const MAX_ITEMS = 200;

/** What the ledger knows about reference ids. */
export interface LedgerView {
  active: ReadonlySet<string>;
  /** Paid off, so archived: it refuses every write (Q50). */
  archived: ReadonlySet<string>;
  /** Ids that once belonged to a security that was deleted: never reused (Q51). */
  deleted: ReadonlySet<string>;
  /** The shape of the list's own ids (a deposit's starts with D). Default: a security's. */
  idShape?: RegExp;
  /** `copiesOf` the entries in the list. */
  copies?: ReadonlyMap<string, string>;
  /** Ids whose earlier replacement still waits for approval. */
  waiting?: ReadonlySet<string>;
}

/** Two entries with the same key are copies of each other (names: case and outer spaces do not count). */
export const copyKey = (e: {
  borrower_name: string;
  depositor_name: string;
  amount: number;
  giving_date: string;
  due_date?: string | null;
}): string =>
  JSON.stringify([
    e.borrower_name.trim().toLowerCase(),
    e.depositor_name.trim().toLowerCase(),
    e.amount,
    e.giving_date,
    e.due_date || null,
  ]);

/** `LedgerView.copies` for these entries: each key to its reference id, with the giving date and without
 *  it (a row whose giving date is blank is compared on the rest). */
export const copiesOf = (entries: (Parameters<typeof copyKey>[0] & { reference_id: string })[]) =>
  new Map(
    entries.flatMap((e) => [
      [copyKey(e), e.reference_id],
      [copyKey({ ...e, giving_date: "" }), e.reference_id],
    ]),
  );

/** A whole-file refusal is a 422 whose `errors[0].code` is one of these. */
export type FileCode = Extract<ImportMessageCode, "file_empty" | "header_missing_required" | "file_unreadable">;
export type PreviewResult = { ok: true; preview: ImportPreview; replaceIds: string[] } | { ok: false; code: FileCode };

export function previewImport(table: string[][], ledger: LedgerView): PreviewResult {
  const [header, ...body] = table;
  if (!header || body.length === 0) return { ok: false, code: "file_empty" };
  const index = new Map(header.map((name, i) => [name.trim().toLowerCase(), i]));
  if (REQUIRED.some((name) => !index.has(name))) return { ok: false, code: "header_missing_required" };
  const cell = (row: string[], name: string) => row[index.get(name) ?? -1]?.trim() ?? "";

  const problems: ImportItem[] = [];
  const notes: ImportItem[] = [];
  const replaceIds: string[] = [];
  let total_new = 0;
  let total_invalid = 0;
  const seen = new Set<string>();
  const ready: { line: number; key: string; anyDate: string; giving: string; reference: string | null }[] = [];

  body.forEach((row, i) => {
    const line = i + 2; // the header is line 1
    const refuse = (code: ImportMessageCode, field: string) => {
      problems.push({ code, line, field });
      return true;
    };
    let reference: string | null = cell(row, "reference_id") || null;
    let bad = false;

    if (cell(row, "borrower_name") === "") bad = refuse("required_blank", "borrower_name");
    const amount = cell(row, "amount");
    if (!/^-?\d+(\.\d+)?$/.test(amount)) bad = refuse("amount_not_number", "amount") || bad;
    else if (amount.startsWith("-")) bad = refuse("amount_negative", "amount") || bad;
    else if (amount.includes(".")) bad = refuse("amount_has_paise", "amount") || bad;
    const giving = cell(row, "giving_date");
    if (giving === "") notes.push({ code: "giving_date_blank", line, field: "giving_date" });
    else if (!isIsoDate(giving)) bad = refuse("date_unreadable", "giving_date") || bad;
    const due = cell(row, "due_date");
    if (due !== "" && !isIsoDate(due)) bad = refuse("date_unreadable", "due_date") || bad;

    if (reference !== null && !(ledger.idShape ?? REFERENCE_ID).test(reference)) {
      // A legacy or free-text id is replaced, not refused: a new one is assigned.
      notes.push({ code: "legacy_reference_id", line, field: "reference_id" });
      reference = null;
    } else if (reference !== null && seen.has(reference)) {
      bad = refuse("reference_id_repeated", "reference_id") || bad;
    } else if (reference !== null) {
      seen.add(reference);
    }

    if (!bad) {
      if (cell(row, "borrower_name").length > MAX_TEXT_LENGTH || Number(amount) > MAX_AMOUNT) {
        bad = refuse("value_out_of_range", Number(amount) > MAX_AMOUNT ? "amount" : "borrower_name");
      } else if (reference !== null) {
        if (ledger.archived.has(reference)) bad = refuse("security_not_active", "reference_id");
        else if (ledger.deleted.has(reference)) bad = refuse("reference_id_retired", "reference_id");
      }
    }
    if (!bad) {
      const entry = {
        borrower_name: cell(row, "borrower_name"),
        depositor_name: cell(row, "depositor_name"),
        amount: Number(amount),
        giving_date: giving || todayIso(),
        due_date: due,
      };
      const anyDate = copyKey({ ...entry, giving_date: "" });
      ready.push({ line, key: copyKey(entry), anyDate, giving, reference });
    }
    if (bad) total_invalid += 1;
    else if (reference !== null && ledger.active.has(reference)) replaceIds.push(reference);
    else total_new += 1;
  });

  const warnings: ImportWarning[] = [];
  for (const { line, key, anyDate, giving, reference } of ready) {
    if (reference !== null) {
      if (ledger.active.has(reference) && ledger.waiting?.has(reference))
        warnings.push({
          code: "replacement_waiting",
          line,
          field: "reference_id",
          reference_id: reference,
          other_line: null,
        });
      continue;
    }
    const reference_id = ledger.copies?.get(giving ? key : anyDate) ?? null;
    const first = (same: (r: (typeof ready)[number]) => boolean) =>
      (ready.find((r) => r.reference !== null && same(r)) ?? ready.find(same))?.line;
    let other = first((r) => r.key === key);
    if (other === line && !giving)
      other = first((r) => r.giving !== "" && r.key !== key && r.anyDate === anyDate) ?? line;
    if (reference_id) warnings.push({ code: "same_as_existing", line, field: null, reference_id, other_line: null });
    else if (other !== undefined && other !== line)
      warnings.push({ code: "same_as_row", line, field: null, reference_id: null, other_line: other });
  }

  const columns = new Set(header.map((h) => h.trim().toLowerCase()));
  return {
    ok: true,
    replaceIds,
    preview: {
      total_new,
      total_replace: replaceIds.length,
      replace_sample: replaceIds.slice(0, 10),
      total_invalid,
      problems: problems.slice(0, MAX_ITEMS),
      problems_truncated: problems.length > MAX_ITEMS,
      notes: notes.slice(0, MAX_ITEMS),
      warnings: warnings.slice(0, MAX_ITEMS),
      total_warnings: warnings.length,
      columns_read: FIELDS.filter((f) => columns.has(f)),
      ignored_columns: [...columns].filter((c) => !FIELDS.includes(c)).length,
    },
  };
}

/** Plain words for each code. The API sends the code; the screen shows only these words. */
export const MESSAGE_TEXT: Record<string, string> = {
  required_blank: "A required value is empty.",
  amount_not_number: "The amount is not a number.",
  amount_negative: "The amount is below zero.",
  amount_has_paise: "The amount has paise; whole rupees only.",
  date_unreadable: "A date could not be read (use YYYY-MM-DD).",
  reference_id_repeated: "The file names this reference id twice.",
  reference_id_retired: "This id belonged to a deleted security and is never reused.",
  security_not_active: "This security is paid off (archived) and refuses changes.",
  reference_id_other_list: "This reference id belongs to the other list. Is this the right file for this list?",
  value_out_of_range: "A value is longer or larger than any security could hold.",
  giving_date_blank: "No giving date; the security is added without one.",
  legacy_reference_id: "The id is not in the form YYYY_MM_NNN; a new one is assigned.",
  value_has_control_character: "A name holds a line break or a character that cannot be printed.",
  row_extra_cells: "The row has more cells than the first line has columns.",
  dates_read_month_first: "Dates were read with the month first (MM/DD/YYYY).",
  dates_ambiguous_day_first: "Some dates can be read two ways. They were read with the day first (DD/MM/YYYY).",
  same_as_existing: "The same entry is already in the list.",
  same_as_row: "The file has the same row twice.",
  replacement_waiting: "Another replacement already waits for approval.",
  row_save_failed: "A row could not be saved, so nothing was imported.",
  ledger_busy: "FinHive is busy with another change. Try again in a moment.",
  ledger_changed: "The ledger changed since the preview, so nothing was imported.",
  file_encoding: "The file's text could not be read. Save it as CSV UTF-8 and try again.",
  file_empty: "The file has no rows.",
  file_too_large: "The file is too large to import.",
  file_too_many_rows: "The file has too many rows. Split it into smaller files.",
  file_too_many_columns: "The file has too many columns.",
  header_looks_like_data: "The first line must hold the column names, not an entry.",
  header_unrecognised: "FinHive does not know the column names in the first line.",
  header_duplicate: "Two columns have the same name.",
  dates_mixed_order: "Some dates have the day first and others the month first. Use YYYY-MM-DD.",
  header_missing_required: "The file lacks a required column (borrower_name and amount).",
  file_unreadable: "The file could not be read.",
  file_type_not_allowed: "Only .csv and .xlsx files can be imported.",
};

/** One warning, in plain words: what the row repeats. */
export function warningText(item: ImportWarning): string {
  if (item.code === "same_as_existing") return `The same as ${item.reference_id}, which is already in the list.`;
  if (item.code === "same_as_row") return `The same as line ${item.other_line} of this file.`;
  if (item.code === "replacement_waiting")
    return `Another replacement of ${item.reference_id} already waits for approval.`;
  return messageText(item.code);
}

export const messageText = (code: string): string => MESSAGE_TEXT[code] ?? "FinHive could not use this.";
