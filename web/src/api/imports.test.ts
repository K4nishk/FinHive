// The import routes as W-I built them, against the stand-in server: multipart in, counts and codes out.
import { beforeEach, describe, expect, it } from "vitest";
import { getApproval } from "@/api/approvals";
import { ApiError, request, setPrototypeRole } from "@/api/client";
import { cancelImport, commitImport, createImport } from "@/api/imports";
import { deleteSecurity, listAllSecurities } from "@/api/securities";
import { resetMock, setMockLatency } from "@/api/mockServer";

beforeEach(() => {
  setMockLatency(0);
  resetMock();
  setPrototypeRole("owner");
});

const HEADER = "reference_id,borrower_name,borrower_group,depositor_name,amount,giving_date";
const csv = (...rows: string[]) => new Blob([[HEADER, ...rows].join("\n")], { type: "text/csv" });
const caught = async (promise: Promise<unknown>) =>
  promise.then(
    () => {
      throw new Error("expected the call to be refused");
    },
    (e: unknown) => e as ApiError,
  );

describe("POST /api/imports (multipart)", () => {
  it("answers 201 with an import id, a 30 minute expiry and COUNTS, and writes nothing", async () => {
    const before = (await listAllSecurities()).length;
    const created = await createImport(
      csv(",ravi,bg1,meera,1000,2026-03-01", ",anil,bg2,meera,0.5,2026-03-01"),
      "loans.csv",
    );
    expect(created.import_id).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
    expect(created.expires_in).toBe(1800);
    expect(created.preview).toMatchObject({ total_new: 1, total_replace: 0, total_invalid: 1 });
    expect(created.preview.problems).toEqual([{ code: "amount_has_paise", line: 3, field: "amount" }]);
    expect((await listAllSecurities()).length).toBe(before);
  });

  it("is multipart only: a JSON body is 415", async () => {
    const error = await caught(request("/api/imports", { method: "POST", body: { filename: "a.csv", csv: "x" } }));
    expect(error).toBeInstanceOf(ApiError);
    expect(error.status).toBe(415);
  });

  it("refuses a bad upload with 422 validation_failed and errors [{loc, code}]", async () => {
    const wrongType = await caught(createImport(csv(",a,b,c,1,2026-03-01"), "securities.txt"));
    expect([wrongType.status, wrongType.errors]).toEqual([
      422,
      [{ loc: ["body", "file"], code: "file_type_not_allowed" }],
    ]);
    const empty = await caught(createImport(new Blob([]), "loans.csv"));
    expect(empty.errors[0]?.code).toBe("file_empty");
    const noRows = await caught(createImport(csv(), "loans.csv"));
    expect(noRows.errors[0]?.code).toBe("file_empty");
    const noColumn = await caught(createImport(new Blob(["borrower_name\nravi"]), "loans.csv"));
    expect(noColumn.errors[0]?.code).toBe("header_missing_required");
  });

  it("413 over 5 MiB, and a viewer is 403", async () => {
    const big = await caught(createImport(new Blob([new Uint8Array(5 * 1024 * 1024 + 1)]), "big.csv"));
    expect(big.status).toBe(413);
    setPrototypeRole("viewer");
    expect((await caught(createImport(csv(",a,b,c,1,2026-03-01"), "a.csv"))).status).toBe(403);
  });
});

describe("POST /api/imports/{id}/commit", () => {
  it("201 {inserted, queued: 0, skipped, skipped_items}: new rows are added at once", async () => {
    const before = (await listAllSecurities()).length;
    const created = await createImport(csv(",ravi,bg1,meera,1000,2026-03-01", ",anil,bg2,meera,x,2026-03-01"), "a.csv");
    const result = await commitImport(created.import_id);
    expect(result).toMatchObject({ inserted: 1, queued: 0, skipped: 1, report_id: null, skipped_truncated: false });
    expect(result.skipped_items).toEqual([{ code: "amount_not_number", line: 3, field: "amount" }]);
    expect((await listAllSecurities()).length).toBe(before + 1);
  });

  it("202 with report_id and status pending when rows replace a security; ONE Replace report holds them", async () => {
    const active = (await listAllSecurities()).filter((l) => l.status === "Active").slice(0, 2);
    const rows = active.map((l) => `${l.reference_id},changed,bg1,meera,777,2026-03-01`);
    const created = await createImport(csv(",ravi,bg1,meera,1000,2026-03-01", ...rows), "a.csv");
    expect(created.preview).toMatchObject({ total_new: 1, total_replace: 2 });
    const result = await commitImport(created.import_id);
    expect(result).toMatchObject({ inserted: 1, queued: 2, status: "pending" });
    const report = await getApproval(result.report_id!);
    expect(report.mode).toBe("Replace");
    expect(report.records).toHaveLength(2);
  });

  it("a preview commits once (second try is 404), and Cancel throws it away", async () => {
    const created = await createImport(csv(",ravi,bg1,meera,1000,2026-03-01"), "a.csv");
    await commitImport(created.import_id);
    expect((await caught(commitImport(created.import_id))).status).toBe(404);
    const other = await createImport(csv(",ravi,bg1,meera,1000,2026-03-01"), "a.csv");
    await cancelImport(other.import_id);
    expect((await caught(commitImport(other.import_id))).status).toBe(404);
  });

  it("409 ledger_changed when the ledger moved since the preview, and nothing is written", async () => {
    const [target] = (await listAllSecurities()).filter((l) => l.status === "Active");
    const created = await createImport(csv(`${target!.reference_id},changed,bg1,meera,777,2026-03-01`), "a.csv");
    // someone deletes the security after the preview: the file no longer matches the book
    await deleteSecurity(target!);
    const before = (await listAllSecurities()).length;
    const error = await caught(commitImport(created.import_id));
    expect(error.status).toBe(409);
    expect(error.code).toBe("ledger_changed");
    expect((await listAllSecurities()).length).toBe(before);
  });
});
