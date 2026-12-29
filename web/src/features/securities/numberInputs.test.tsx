// @vitest-environment jsdom
// Lane RATE (Q114, Q115, Q116): the rate labels, the empty rate fields, and the number-input sweep
// for the Extend dialog, the Paid-off dialog, the New security dialog and the grid's amount edit.
// Every number box is tried with a whole number, a decimal the server takes, the limits and an empty
// field. The box is also asked what the browser's own check says (`validity`), because a `step` of
// "0.1" refuses 2.25 before our code is ever reached.
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { seedSecurities } from "@/api/mockSeed";
import type { Security } from "@/api/types";
import { ExtendDialog, PaidOffDialog } from "./ActionDialogs";
import { NewSecurityDialog } from "./NewSecurityDialog";
import { toPatch } from "./SpreadsheetTab";

afterEach(cleanup);

const base = seedSecurities(1)[0]!;
const security: Security = { ...base, reference_id: "2025_01_001", giving_date: "2025-01-10", due_date: "2025-04-10" };

const field = (label: string) => screen.getByLabelText(label) as HTMLInputElement;
const typeInto = (label: string, value: string) => fireEvent.change(field(label), { target: { value } });
const sendButton = (name: string) => screen.getByRole("button", { name }) as HTMLButtonElement;

function extend() {
  const onSubmit = vi.fn();
  render(<ExtendDialog securities={[security]} onOpenChange={() => undefined} onSubmit={onSubmit} busy={false} />);
  return onSubmit;
}

function paidOff() {
  const onSubmit = vi.fn();
  render(<PaidOffDialog security={security} onOpenChange={() => undefined} onSubmit={onSubmit} busy={false} />);
  return onSubmit;
}

describe("labels and empty rate fields (Q114, Q115)", () => {
  it("the Extend dialog says Annual Interest Rate (%) and Annual Commission Rate (%), and both start empty", () => {
    const onSubmit = extend();

    expect(field("Annual Interest Rate (%)").value).toBe("");
    expect(field("Annual Commission Rate (%)").value).toBe("");
    expect(screen.queryByText("Interest %")).toBeNull();
    expect(screen.queryByText("Commission %")).toBeNull();
    expect(sendButton("Extend").disabled).toBe(true);
    // Each empty field says so in its own words, until a valid rate is typed.
    expect(screen.getByText("Enter the annual interest rate.")).toBeTruthy();
    expect(screen.getByText("Enter the annual commission rate.")).toBeTruthy();

    typeInto("Annual Interest Rate (%)", "2");
    expect(sendButton("Extend").disabled).toBe(true); // the commission is still empty
    expect(screen.queryByText("Enter the annual interest rate.")).toBeNull();
    expect(screen.getByText("Enter the annual commission rate.")).toBeTruthy();
    fireEvent.submit(sendButton("Extend").closest("form")!);
    expect(onSubmit).not.toHaveBeenCalled();

    typeInto("Annual Commission Rate (%)", "0");
    expect(sendButton("Extend").disabled).toBe(false);
    fireEvent.click(sendButton("Extend"));
    expect(onSubmit).toHaveBeenCalledWith(expect.objectContaining({ interest_rate: "2", commission_rate: "0" }));
  });

  it("the Paid-off dialog says Annual Interest Rate (%), starts empty, and keeps its hidden commission of 0", () => {
    const onSubmit = paidOff();

    expect(field("Annual Interest Rate (%)").value).toBe("");
    expect(screen.queryByText("Interest rate (%)")).toBeNull();
    expect(screen.queryByLabelText(/commission/i)).toBeNull(); // no commission field here
    expect(sendButton("Send for approval").disabled).toBe(true);
    expect(screen.getByText("Enter the annual interest rate.")).toBeTruthy();
    fireEvent.submit(sendButton("Send for approval").closest("form")!);
    expect(onSubmit).not.toHaveBeenCalled();

    typeInto("Annual Interest Rate (%)", "2");
    fireEvent.click(sendButton("Send for approval"));
    expect(onSubmit).toHaveBeenCalledWith(
      expect.objectContaining({ interest_rate: "2", commission_rate: "0", tds_flag: false }),
    );
  });
});

describe("rate boxes take what the server takes (Q116)", () => {
  // [label, dialog opener]. Interest and commission take 0 to 100 with up to two decimals on the server (the ledger keeps two).
  const boxes: [string, () => ReturnType<typeof vi.fn>, string][] = [
    ["Extend: Annual Interest Rate (%)", extend, "Annual Interest Rate (%)"],
    ["Extend: Annual Commission Rate (%)", extend, "Annual Commission Rate (%)"],
    ["Paid off: Annual Interest Rate (%)", paidOff, "Annual Interest Rate (%)"],
  ];

  it.each(boxes)(
    "%s: the browser's own check accepts whole numbers and decimals up to two places",
    (_n, open, label) => {
      open();
      const box = field(label);
      for (const value of ["12", "12.5", "2.25", "0", "100", ".5"]) {
        typeInto(label, value);
        expect(box.validity.valid, `the browser refuses "${value}"`).toBe(true);
      }
    },
  );

  it.each(boxes)("%s: a rate over 100 is refused before it is sent", (_n, open, label) => {
    open();
    typeInto(label, "101");
    expect(screen.getByText(/must be a number from 0 to 100, with at most two decimals/)).toBeTruthy();
  });

  it("Extend sends each rate as typed, and 100 and 2 decimals go through", () => {
    const onSubmit = extend();
    typeInto("Annual Interest Rate (%)", "12.25");
    typeInto("Annual Commission Rate (%)", "100");
    fireEvent.click(sendButton("Extend"));
    expect(onSubmit).toHaveBeenLastCalledWith(
      expect.objectContaining({ interest_rate: "12.25", commission_rate: "100" }),
    );

    typeInto("Annual Interest Rate (%)", "2.25");
    typeInto("Annual Commission Rate (%)", ".5");
    fireEvent.click(sendButton("Extend"));
    expect(onSubmit).toHaveBeenLastCalledWith(
      expect.objectContaining({ interest_rate: "2.25", commission_rate: "0.5" }),
    );
  });

  it.each(["100.01", "-1", "2.255", "2.2575"])("Extend refuses %j", (value) => {
    const onSubmit = extend();
    typeInto("Annual Commission Rate (%)", "0");
    typeInto("Annual Interest Rate (%)", value);
    expect(sendButton("Extend").disabled).toBe(true);
    fireEvent.submit(sendButton("Extend").closest("form")!);
    expect(onSubmit).not.toHaveBeenCalled();
  });

  it.each(["12", "12.5", "2.25", "100", ".5"])("Paid off takes %j and sends it", (value) => {
    const onSubmit = paidOff();
    typeInto("Annual Interest Rate (%)", value);
    expect(sendButton("Send for approval").disabled).toBe(false);
    fireEvent.click(sendButton("Send for approval"));
    expect(onSubmit).toHaveBeenCalledTimes(1);
  });

  it.each(["101", "-1", "2.255", "2.2575"])("Paid off refuses %j", (value) => {
    const onSubmit = paidOff();
    typeInto("Annual Interest Rate (%)", value);
    expect(sendButton("Send for approval").disabled).toBe(true);
    fireEvent.submit(sendButton("Send for approval").closest("form")!);
    expect(onSubmit).not.toHaveBeenCalled();
  });
});

describe("Extend by (a whole number of months or days, 1 to 3650)", () => {
  const fill = () => {
    typeInto("Annual Interest Rate (%)", "2");
    typeInto("Annual Commission Rate (%)", "0");
  };

  it.each(["1", "12", "3650"])("takes %j", (value) => {
    const onSubmit = extend();
    fill();
    typeInto("Extend by", value);
    expect(field("Extend by").validity.valid).toBe(true);
    fireEvent.click(sendButton("Extend"));
    expect(onSubmit).toHaveBeenCalledWith(expect.objectContaining({ extension_period: Number(value) }));
  });

  it.each(["0", "3651", "12.5", ""])("refuses %j", (value) => {
    const onSubmit = extend();
    fill();
    typeInto("Extend by", value);
    expect(sendButton("Extend").disabled).toBe(true);
    fireEvent.submit(sendButton("Extend").closest("form")!);
    expect(onSubmit).not.toHaveBeenCalled();
  });
});

describe("the New security dialog's number boxes", () => {
  function newSecurity() {
    const onCreate = vi.fn().mockResolvedValue(undefined);
    render(<NewSecurityDialog open onOpenChange={() => undefined} onCreate={onCreate} busy={false} />);
    typeInto("Borrower", "b1");
    typeInto("Borrower group", "bg1");
    typeInto("Depositor", "d1");
    return onCreate;
  }
  const submit = () => fireEvent.submit(sendButton("Save security").closest("form")!);
  const AMOUNT = "Amount (₹, whole rupees)";

  it.each([
    ["12", 12],
    ["0", 0],
    ["1000000000000", 10 ** 12],
  ])("Amount takes %j", async (value, amount) => {
    const onCreate = newSecurity();
    typeInto(AMOUNT, value);
    submit();
    await vi.waitFor(() => expect(onCreate).toHaveBeenCalledWith(expect.objectContaining({ amount })));
  });

  it.each([
    ["", "an empty amount is not 0: say so"],
    ["12.5", "rupees are whole"],
    ["1000000000001", "the server's limit is 10^12"],
  ])("Amount refuses %j (%s)", (value) => {
    const onCreate = newSecurity();
    typeInto(AMOUNT, value);
    submit();
    expect(onCreate).not.toHaveBeenCalled();
    expect(screen.getByText(/The amount is whole rupees, from 0 to 1,000,000,000,000\./)).toBeTruthy();
  });

  it.each([
    ["6", 6],
    ["999", 999],
    ["", null], // optional: a due date can be given instead
  ])("Due period takes %j", async (value, period) => {
    const onCreate = newSecurity();
    typeInto(AMOUNT, "100");
    typeInto("Due period (months)", value);
    submit();
    await vi.waitFor(() => expect(onCreate).toHaveBeenCalledWith(expect.objectContaining({ due_period: period })));
  });

  it.each(["0", "1000", "12.5"])("Due period refuses %j", (value) => {
    const onCreate = newSecurity();
    typeInto(AMOUNT, "100");
    typeInto("Due period (months)", value);
    submit();
    expect(onCreate).not.toHaveBeenCalled();
    expect(screen.getByText("The due period is a whole number of months, 1 to 999.")).toBeTruthy();
  });
});

describe("a typed amount in the grid (toPatch)", () => {
  it.each([
    [12, 12],
    ["12", 12],
    [" 12 ", 12],
    ["12.0", 12],
    [0, 0],
    [10 ** 12, 10 ** 12],
  ])("takes %j", (raw, amount) => {
    expect(toPatch("amount", raw)).toEqual({ amount });
  });

  it.each([null, undefined, "", "  ", 12.5, "12.5", -1, 10 ** 12 + 1, "abc"])("refuses %j", (raw) => {
    expect(toPatch("amount", raw)).toBe("The amount is whole rupees, from 0 to 1,000,000,000,000.");
  });
});
