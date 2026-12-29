// @vitest-environment jsdom
// Q101: the Extend dialog never extends a security from its giving date. A security with no due date says
// "Set a due date first". The one-security extend answers 200 on this base and 202 after W-M: both work.
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { seedSecurities } from "@/api/mockSeed";
import { setTransportForTests } from "@/api/client";
import { extendSecurities } from "@/api/securities";
import type { Security } from "@/api/types";
import { formatDate } from "@/lib/utils";
import { ExtendDialog } from "./ActionDialogs";
import { canEditCell } from "./SpreadsheetTab";

afterEach(() => {
  cleanup();
  setTransportForTests(null);
});

const base = seedSecurities(1)[0]!;
const dated: Security = { ...base, reference_id: "2025_01_001", giving_date: "2025-01-10", due_date: "2025-04-10" };
const undated: Security = {
  ...base,
  reference_id: "2025_01_002",
  giving_date: "2025-01-10",
  due_date: null,
  due_period: null,
};

function show(securities: Security[]) {
  const onSubmit = vi.fn();
  render(<ExtendDialog securities={securities} onOpenChange={() => undefined} onSubmit={onSubmit} busy={false} />);
  const send = screen.getByRole("button", { name: "Extend" }) as HTMLButtonElement;
  return { onSubmit, send };
}

/** The rates start empty (Q115): type them, as the person does. */
function typeRates() {
  fireEvent.change(screen.getByLabelText("Annual Interest Rate (%)"), { target: { value: "2" } });
  fireEvent.change(screen.getByLabelText("Annual Commission Rate (%)"), { target: { value: "0" } });
}

describe("the Extend dialog", () => {
  it("refuses a security with no due date, says what to do, and shows no date worked out from the giving date", () => {
    const { send, onSubmit } = show([undated]);

    expect(screen.getByRole("alert").textContent).toContain("Set a due date first");
    expect(send.disabled).toBe(true);
    expect(screen.queryByText(/New due date/)).toBeNull();
    fireEvent.submit(send.closest("form")!);
    expect(onSubmit).not.toHaveBeenCalled();
  });

  it("does not say what the server will do before it has answered", () => {
    show([dated]);

    // One security is 200 (applied) on this base and 202 (queued) after W-M: the toast says which.
    const text = screen.getByRole("dialog").textContent ?? "";
    expect(text).toContain("This page says which");
    expect(text).not.toContain("Extending goes to an owner for approval");
  });

  it("shows the new due date from the security's due date and sends it for approval", () => {
    const { send, onSubmit } = show([dated]);
    typeRates();

    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.getByText(/New due date/).textContent).toBe(`New due date: ${formatDate("2025-07-10")}`); // 3 months after 10 April
    expect(send.disabled).toBe(false);
    fireEvent.click(send);
    expect(onSubmit).toHaveBeenCalledWith(
      expect.objectContaining({ extension_period: 3, extension_period_unit: "months" }),
    );
  });

  it("refuses a group when any security in it has no due date, and names that security", () => {
    const { send } = show([dated, undated]);

    const alert = screen.getByRole("alert").textContent ?? "";
    expect(alert).toContain("Set a due date first");
    expect(alert).toContain(undated.reference_id);
    expect(alert).not.toContain(dated.reference_id);
    expect(send.disabled).toBe(true);
  });
});

describe("the Due on cell", () => {
  it("can be filled where it is empty and never changed where it is set; other editable cells stay editable", () => {
    expect(canEditCell("due_date", undated)).toBe(true);
    expect(canEditCell("due_date", dated)).toBe(false);
    expect(canEditCell("amount", dated)).toBe(true);
    expect(canEditCell("giving_date" as never, dated)).toBe(false);
    expect(canEditCell(undefined, dated)).toBe(false);
  });
});

describe("extending through the API", () => {
  const answer = (status: number, body: unknown) =>
    new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
  const terms = {
    extension_period: 3,
    extension_period_unit: "months" as const,
    interest_rate: "2",
    commission_rate: "0",
    tds_flag: false,
  };

  function transportAnswering(status: number, body: unknown) {
    const seen: { url: string; ifMatch: string | null; body: unknown }[] = [];
    setTransportForTests(async (url, init) => {
      seen.push({
        url: String(url),
        ifMatch: new Headers(init?.headers).get("If-Match"),
        body: JSON.parse(String(init?.body)),
      });
      return answer(status, body);
    });
    return seen;
  }

  it("one security answered 200 (this base): the security is applied, with If-Match on its version", async () => {
    const seen = transportAnswering(200, { ...dated, row_version: 2 });
    const outcome = await extendSecurities([{ ...dated, row_version: 1 }], terms);

    expect(outcome.kind).toBe("applied");
    expect(seen[0]).toMatchObject({ url: "/api/securities/extend", ifMatch: '"v1"' });
  });

  it("one security answered 202 (after W-M): it is queued for approval, never shown as applied", async () => {
    transportAnswering(202, { report_id: "r-1", status: "pending" });
    expect(await extendSecurities([dated], terms)).toEqual({ kind: "queued", reportId: "r-1" });
  });

  it("several securities answer 202 and carry no If-Match", async () => {
    const seen = transportAnswering(202, { report_id: "r-2", status: "pending" });
    expect(await extendSecurities([dated, { ...dated, reference_id: "2025_01_003" }], terms)).toEqual({
      kind: "queued",
      reportId: "r-2",
    });
    expect(seen[0]?.ifMatch).toBeNull();
  });
});
