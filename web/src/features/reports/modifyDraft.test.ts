import { describe, expect, it } from "vitest";
import type { ReportRow } from "@/api/types";
import { blockingMessage, changedRecords, editsOf, mixedUnits, previewRow, setTds, startDraft } from "./modifyDraft";

function row(id: number, extra: Partial<ReportRow> = {}): ReportRow {
  return {
    id,
    report_id: "RPT_1",
    reference_id: `2025_01_00${id}`,
    borrower_name: "a",
    depositor_name: "b",
    depositor_group: null,
    amount: 100000,
    giving_date: "2025-01-01",
    due_date: "2025-04-01",
    extension_period: 3,
    extension_period_unit: "months",
    interest_rate: "2",
    commission_rate: "0",
    tds_flag: false,
    interest_amount: "500.00",
    commission_amount: "0.00",
    tds_amount: "0.00",
    chq_amount: "500.00",
    post_extension_giving_date: "2025-04-01",
    post_extension_due_date: "2025-07-01",
    paidoff_date: null,
    row_version: 1,
    ...extra,
  };
}

describe("TDS in Modify (Q78): the commission rate is locked", () => {
  it("ticking TDS changes only the TDS flag; the commission rate stays as entered and Save is never blocked by it", () => {
    const records = [row(1, { commission_rate: "1.5" }), row(2)];
    const draft = startDraft(records);
    expect(draft[1]).toMatchObject({ tds: false, commission: "1.5" });
    draft[1] = setTds(draft[1]!, true);
    expect(draft[1]).toMatchObject({ tds: true, commission: "1.5" });
    expect(blockingMessage(records, draft)).toBeNull();
    expect(editsOf(records, draft)).toEqual([
      { record_id: 1, extension_period: 3, extension_period_unit: "months", tds_flag: true, commission_rate: "1.5" },
    ]);
  });

  it("toggling TDS changes only the TDS amount and the cheque, not the commission amount", () => {
    const records = [row(1, { commission_rate: "1" })];
    const draft = startDraft(records);
    const before = previewRow(records[0]!, draft[1]!)!;
    const after = previewRow(records[0]!, setTds(draft[1]!, true))!;
    expect(after.commission).toBe(before.commission);
    expect(after.commission).toBe("250.00");
    expect(after.interest).toBe(before.interest);
    expect(before).toMatchObject({ tds: "0.00", cheque: "500.00" });
    expect(after).toMatchObject({ tds: "50.00", cheque: "450.00" });
  });

  it("unticking TDS keeps the commission rate too", () => {
    const records = [row(1, { tds_flag: true, commission_rate: "1" })];
    const draft = startDraft(records);
    draft[1] = setTds(draft[1]!, false);
    expect(editsOf(records, draft)).toEqual([
      { record_id: 1, extension_period: 3, extension_period_unit: "months", tds_flag: false, commission_rate: "1" },
    ]);
  });
});

describe("the draft", () => {
  it("only changed rows are sent, and a preview shows the new figures at once", () => {
    const records = [row(1), row(2), row(3)];
    const draft = startDraft(records);
    expect(changedRecords(records, draft)).toHaveLength(0);
    draft[2] = { ...draft[2]!, period: "10", unit: "days" };
    draft[3] = { ...draft[3]!, period: "0" };
    expect(changedRecords(records, draft).map((r) => r.id)).toEqual([2, 3]);
    expect(previewRow(records[1]!, draft[2]!)).toMatchObject({ interest: "54.79", newDue: "2025-04-11" });
    expect(previewRow(records[2]!, draft[3]!)).toMatchObject({
      interest: "0.00",
      newDue: "2025-04-01",
      newGiving: "2025-01-01",
    });
  });

  it("period must be 0 to 999", () => {
    const records = [row(1)];
    const draft = startDraft(records);
    for (const bad of ["1000", "-1", "", "2.5", "abc"]) {
      draft[1] = { ...draft[1]!, period: bad };
      // an unparseable period is a change too, so Save is blocked with the message
      expect(blockingMessage(records, draft)).toMatch(/Period must be a whole number from 0 to 999/);
    }
    draft[1] = { ...draft[1]!, period: "999" };
    expect(blockingMessage(records, draft)).toBeNull();
  });

  it("months and days together are Both", () => {
    expect(mixedUnits([{ extension_period_unit: "months" }, { extension_period_unit: "days" }])).toBe(true);
    expect(mixedUnits([{ extension_period_unit: "days" }, { extension_period_unit: "days" }])).toBe(false);
  });
});
