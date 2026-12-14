// Lane RATE (Q116): the text of a number field, read the way the server reads it.
// The server's limits: a rate is 0 to 100 with at most four decimals on every route a person types a
// rate into (Extend, Paid off, the calculator); a Modify row's interest rate has two (the ledger keeps
// two). A whole number is a plain integer inside the route's range.
import { describe, expect, it } from "vitest";
import { parseInterestInput, parseRate, rateProblem, rateToSend, wholeNumber } from "./money";

describe("parseRate: a plain decimal in ten-thousandths", () => {
  it.each([
    ["12", 120000n],
    ["12.5", 125000n],
    ["2.25", 22500n],
    ["2.2575", 22575n],
    ["0", 0n],
    ["100", 1000000n],
    [" 12 ", 120000n], // a space either side is not part of the number
    [".5", 5000n], // the browser's number box and the server both take it
    ["5.", 50000n],
  ])("reads %j", (text, scaled) => {
    expect(parseRate(text)).toBe(scaled);
  });

  it.each(["", " ", ".", "-1", "1e1", "1,5", "abc", "2.25575", "1 2"])("refuses %j", (text) => {
    expect(parseRate(text)).toBeNull();
  });
});

describe("parseInterestInput: a Modify row's rate has two decimals at most", () => {
  it.each([
    ["12", 120000n],
    ["2.25", 22500n],
    [" 2.25 ", 22500n],
    [".5", 5000n],
  ])("reads %j", (text, scaled) => {
    expect(parseInterestInput(text)).toBe(scaled);
  });

  it.each(["", "2.255", "-1", "abc"])("refuses %j", (text) => {
    expect(parseInterestInput(text)).toBeNull();
  });
});

describe("rateProblem and rateToSend: the rate the server takes", () => {
  it.each([
    ["12", "12"],
    ["12.5", "12.5"],
    ["2.25", "2.25"],
    ["2.2575", "2.2575"],
    ["0", "0"],
    ["100", "100"],
    [" 12 ", "12"],
    [".5", "0.5"],
    ["05", "5"],
  ])("takes %j and sends %j", (text, sent) => {
    expect(rateProblem(text, "interest")).toBeNull();
    expect(rateToSend(text)).toBe(sent);
  });

  it("says what to do when the field is empty, in the field's own words", () => {
    expect(rateProblem("", "interest")).toBe("Enter the annual interest rate.");
    expect(rateProblem("  ", "commission")).toBe("Enter the annual commission rate.");
  });

  it.each(["101", "100.0001", "-1", "2.25575", "abc", "1e1"])("refuses %j with the limits", (text) => {
    expect(rateProblem(text, "commission")).toBe(
      "Annual commission rate must be a number from 0 to 100, with at most four decimals.",
    );
    expect(rateToSend(text)).toBeNull();
  });
});

describe("wholeNumber: an integer inside the route's range", () => {
  it.each([
    ["12", 1, 3650, 12],
    [" 12 ", 1, 3650, 12],
    ["12.0", 1, 3650, 12],
    ["3650", 1, 3650, 3650],
    ["0", 0, 999, 0],
    ["007", 1, 999, 7],
  ])("reads %j", (text, min, max, value) => {
    expect(wholeNumber(text, min, max)).toBe(value);
  });

  it.each([
    ["", 1, 3650],
    ["12.5", 1, 3650],
    ["0", 1, 3650],
    ["3651", 1, 3650],
    ["-3", 0, 999],
    ["1e2", 1, 999],
    ["0x10", 1, 999],
    ["abc", 1, 999],
  ])("refuses %j (range %i to %i)", (text, min, max) => {
    expect(wholeNumber(text, min, max)).toBeNull();
  });
});
