import { describe, expect, it } from "vitest";
import openapi from "@/api/openapi.json";
import { parseCsv } from "@/lib/csv";
import { copiesOf, MESSAGE_TEXT, messageText, previewImport, type LedgerView } from "./importPreview";
import { buildSampleCsv } from "./sample";

const ledger: LedgerView = {
  active: new Set(["2026_01_001"]),
  archived: new Set(["2026_01_002"]),
  deleted: new Set(["2026_01_009"]),
};
const HEADER = "reference_id,borrower_name,borrower_group,depositor_name,amount,giving_date,due_date";
const row = (over: Partial<Record<string, string>> = {}) => {
  const f = {
    ref: "",
    borrower: "ravi",
    group: "bg1",
    depositor: "meera",
    amount: "1000",
    giving: "2026-03-01",
    due: "",
    ...over,
  };
  return `${f.ref},${f.borrower},${f.group},${f.depositor},${f.amount},${f.giving},${f.due}`;
};
const check = (...rows: string[]) => {
  const result = previewImport(parseCsv([HEADER, ...rows].join("\n")), ledger);
  if (!result.ok) throw new Error(result.code);
  return result.preview;
};

describe("the words for a code", () => {
  it("has a sentence for every code the API can send, and shows no raw code for one it does not know", () => {
    const codes: string[] = openapi.components.schemas.ImportMessageCode.enum;
    expect(codes.filter((code) => !(code in MESSAGE_TEXT))).toEqual([]);
    expect(messageText("a_new_code")).not.toContain("a_new_code");
  });
});

describe("import preview: W-I's shape (counts, then problems as code + line + field)", () => {
  it("a row with no id, or an unused id, is new", () => {
    expect(check(row(), row({ ref: "2026_03_050" }))).toMatchObject({
      total_new: 2,
      total_replace: 0,
      total_invalid: 0,
      problems: [],
    });
  });

  it("a row that names an active security replaces it, and the sample lists the id", () => {
    expect(check(row({ ref: "2026_01_001" }))).toMatchObject({
      total_new: 0,
      total_replace: 1,
      replace_sample: ["2026_01_001"],
      total_invalid: 0,
    });
  });

  it.each([
    ["required_blank", "borrower_name", row({ borrower: "" })],
    ["amount_not_number", "amount", row({ amount: "lots" })],
    ["amount_negative", "amount", row({ amount: "-5" })],
    ["amount_has_paise", "amount", row({ amount: "12.5" })],
    ["date_unreadable", "giving_date", row({ giving: "2026-02-30" })],
    ["date_unreadable", "due_date", row({ due: "tomorrow" })],
    ["reference_id_retired", "reference_id", row({ ref: "2026_01_009" })], // Q51
    ["security_not_active", "reference_id", row({ ref: "2026_01_002" })], // Q50
    ["value_out_of_range", "amount", row({ amount: "9999999999999" })],
  ])("skips the row with %s on %s", (code, field, line) => {
    const preview = check(line);
    expect(preview.total_invalid).toBe(1);
    expect(preview.problems).toEqual([{ code, line: 2, field }]);
  });

  it("repeats: the first mention counts, the second is skipped with its line", () => {
    const preview = check(row({ ref: "2026_01_001" }), row({ ref: "2026_01_001" }));
    expect(preview).toMatchObject({ total_replace: 1, total_invalid: 1 });
    expect(preview.problems).toEqual([{ code: "reference_id_repeated", line: 3, field: "reference_id" }]);
  });

  it("a legacy id is a note and the row is new; a blank giving date is a note too", () => {
    const preview = check(row({ ref: "SECURITY-7" }), row({ giving: "" }));
    expect(preview).toMatchObject({ total_new: 2, total_invalid: 0 });
    expect(preview.notes.map((n) => n.code)).toEqual(["legacy_reference_id", "giving_date_blank"]);
  });

  it("a blank giving date matches an entry, or a row of the file, of any date", () => {
    const entry = { borrower_name: "ravi", depositor_name: "meera", amount: 1000, giving_date: "2026-01-05" };
    const copies = copiesOf([{ ...entry, reference_id: "2026_01_001" }]);
    const warned = (view: LedgerView, ...rows: string[]) => {
      const result = previewImport(parseCsv([HEADER, ...rows].join("\n")), view);
      if (!result.ok) throw new Error(result.code);
      return result.preview.warnings.map((w) => [w.code, w.line, w.reference_id ?? w.other_line]);
    };
    expect(warned({ ...ledger, copies }, row({ giving: "" }), row())).toEqual([["same_as_existing", 2, "2026_01_001"]]);
    expect(warned(ledger, row(), row({ giving: "" }))).toEqual([["same_as_row", 3, 2]]);
    expect(warned(ledger, row({ giving: "" }), row())).toEqual([["same_as_row", 2, 3]]);
    expect(warned(ledger, row({ giving: "" }), row({ giving: "" }))).toEqual([["same_as_row", 3, 2]]);
  });

  it("never carries cell text: only codes, lines and our field names", () => {
    const preview = check(row({ borrower: "secret name", ref: "2026_01_009" }), row({ borrower: "" }));
    expect(JSON.stringify(preview)).not.toContain("secret");
    for (const item of [...preview.problems, ...preview.notes])
      expect(Object.keys(item).sort()).toEqual(["code", "field", "line"]);
  });

  it("needs only borrower_name and amount as columns, and some rows, or the whole file is refused", () => {
    expect(previewImport(parseCsv("reference_id,borrower_name\n1,x"), ledger)).toEqual({
      ok: false,
      code: "header_missing_required",
    });
    expect(previewImport(parseCsv("borrower_name,amount\nravi,10"), ledger)).toMatchObject({ ok: true });
    expect(previewImport(parseCsv(HEADER), ledger)).toEqual({ ok: false, code: "file_empty" });
  });

  it("reads the columns it knows and counts the rest as ignored", () => {
    const result = previewImport(parseCsv("borrower_name,amount,colour\nravi,10,red"), ledger);
    expect(result.ok && result.preview).toMatchObject({
      columns_read: ["borrower_name", "amount"],
      ignored_columns: 1,
    });
  });

  it("the sample CSV shows the codes a CSV can carry (a minus-sign cell is guarded when written, so amount_negative has its own test above), and both counts", () => {
    const sample = buildSampleCsv({ active: "2026_01_001", archived: "2026_01_002", deleted: "2026_01_009" });
    const result = previewImport(parseCsv(sample), ledger);
    if (!result.ok) throw new Error(result.code);
    const preview = result.preview;
    expect(preview).toMatchObject({ total_new: 5, total_replace: 1, total_invalid: 8 });
    expect(new Set(preview.problems.map((p) => p.code))).toEqual(
      new Set([
        "required_blank",
        "amount_not_number",
        "amount_has_paise",
        "date_unreadable",
        "reference_id_repeated",
        "reference_id_retired",
        "security_not_active",
        "value_out_of_range",
      ]),
    );
  });
});
