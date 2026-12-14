import { describe, expect, it } from "vitest";
import type { ReportRow } from "@/api/types";
import { blockingMessage, changedRecords, commissionText, editsOf, mixedUnits, startDraft } from "./modifyDraft";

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

describe("TDS in Modify (Q77)", () => {
  it("ticking TDS changes only the TDS flag, and Save is never blocked by it", () => {
    const records = [row(1, { commission_rate: "1.5" }), row(2)];
    const draft = startDraft(records);
    expect(draft[1]).toEqual({ period: "3", unit: "months", tds: false, interest: "2" });
    draft[1] = { ...draft[1]!, tds: true };
    expect(blockingMessage(records, draft)).toBeNull();
    expect(editsOf(records, draft)).toEqual([
      { record_id: 1, extension_period: 3, extension_period_unit: "months", tds_flag: true },
    ]);
  });

  it("a row whose rate did not move never sends a rate", () => {
    const records = [row(1, { commission_rate: "1", interest_rate: "2" })];
    const draft = startDraft(records);
    draft[1] = { ...draft[1]!, tds: true, period: "10", unit: "days", interest: "2.00" }; // same number, other spelling
    for (const edit of editsOf(records, draft)) {
      expect(Object.keys(edit).sort()).toEqual(["extension_period", "extension_period_unit", "record_id", "tds_flag"]);
    }
  });

  it("unticking TDS is a change of the flag alone", () => {
    const records = [row(1, { tds_flag: true, commission_rate: "1" })];
    const draft = startDraft(records);
    draft[1] = { ...draft[1]!, tds: false };
    expect(editsOf(records, draft)).toEqual([
      { record_id: 1, extension_period: 3, extension_period_unit: "months", tds_flag: false },
    ]);
  });
});

describe("the row's Annual Interest Rate (Q113): total 15, row 1 is 12 + 3, row 2 is 13.5 + 1.5", () => {
  const records = [
    row(1, { interest_rate: "12.00", commission_rate: "3.00" }),
    row(2, { interest_rate: "13.50", commission_rate: "1.50" }),
  ];

  it("starts at the row's own rate, without trailing zeros", () => {
    const draft = startDraft(records);
    expect([draft[1]!.interest, draft[2]!.interest]).toEqual(["12", "13.5"]);
    expect(changedRecords(records, draft)).toHaveLength(0); // opening Modify changes nothing
  });

  it("the commission is the total less the interest, as typed", () => {
    const draft = startDraft(records);
    expect(commissionText(records[0]!, draft[1]!)).toBe("3");
    expect(commissionText(records[1]!, draft[2]!)).toBe("1.5");
    draft[1] = { ...draft[1]!, interest: "13.5" };
    expect(commissionText(records[0]!, draft[1]!)).toBe("1.5");
    draft[1] = { ...draft[1]!, interest: "0" };
    expect(commissionText(records[0]!, draft[1]!)).toBe("15");
    draft[1] = { ...draft[1]!, interest: "15" };
    expect(commissionText(records[0]!, draft[1]!)).toBe("0");
    draft[1] = { ...draft[1]!, interest: "7.25" };
    expect(commissionText(records[0]!, draft[1]!)).toBe("7.75"); // exact, no float noise
  });

  it("there is no commission to show above the total, below 0, past two decimals or when it is not a number", () => {
    const draft = startDraft(records);
    for (const bad of ["15.01", "-1", "1.234", "", "abc", "1e1"]) {
      draft[1] = { ...draft[1]!, interest: bad };
      expect(commissionText(records[0]!, draft[1]!)).toBeNull();
      expect(blockingMessage(records, draft)).toMatch(/Annual Interest Rate must be a number from 0 to 15 /);
    }
  });

  it("a moved rate is a change, and Save sends only that rate, never the commission", () => {
    const draft = startDraft(records);
    draft[2] = { ...draft[2]!, interest: "12" };
    expect(changedRecords(records, draft).map((r) => r.id)).toEqual([2]);
    expect(editsOf(records, draft)).toEqual([
      { record_id: 2, extension_period: 3, extension_period_unit: "months", tds_flag: false, interest_rate: "12" },
    ]);
    expect(blockingMessage(records, draft)).toBeNull();
  });

  it("a rate with trailing zeros that equals the row's own is not a change", () => {
    const draft = startDraft(records);
    draft[2] = { ...draft[2]!, interest: "13.50" };
    expect(changedRecords(records, draft)).toHaveLength(0);
  });
});

describe("the draft", () => {
  it("only changed rows are sent", () => {
    const records = [row(1), row(2), row(3)];
    const draft = startDraft(records);
    expect(changedRecords(records, draft)).toHaveLength(0);
    draft[2] = { ...draft[2]!, period: "10", unit: "days" };
    draft[3] = { ...draft[3]!, period: "0" };
    expect(changedRecords(records, draft).map((r) => r.id)).toEqual([2, 3]);
    expect(editsOf(records, draft).map((e) => [e.record_id, e.extension_period, e.extension_period_unit])).toEqual([
      [2, 10, "days"],
      [3, 0, "months"],
    ]);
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
