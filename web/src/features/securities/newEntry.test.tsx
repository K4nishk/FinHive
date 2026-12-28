// @vitest-environment jsdom
// The goal of 28 December: an entry by hand is simple, quick and repeatable. Known names are suggested, the
// group fills itself, and Save and add another keeps the group and the date. Made-up names only.
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { useState } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { seedSecurities } from "@/api/mockSeed";
import type { Security, SecurityCreate } from "@/api/types";
import { suggestionsFor } from "@/components/ui/suggest";
import { NewSecurityDialog } from "./NewSecurityDialog";
import { knownOf } from "./knownNames";

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

const base = seedSecurities(1)[0]!;
const row = (borrower: string, group: string, giving: string, depositor = "zed testwala"): Security => ({
  ...base,
  reference_id: `2026_01_${giving.slice(-2)}1`,
  borrower_name: borrower,
  borrower_group: group,
  depositor_name: depositor,
  depositor_group: "zed group",
  giving_date: giving,
});
const ROWS = [
  row("asha sample", "old group", "2026-01-01"),
  row("asha sample", "sample group", "2026-05-02"),
  row("ashok example", "example group", "2026-02-03"),
  row("bina asher", "asher group", "2026-02-04"),
];

function open(onCreate: (s: SecurityCreate) => Promise<unknown> = () => Promise.resolve()) {
  const create = vi.fn(onCreate);
  const closed = vi.fn();
  function Page() {
    const [shown, setShown] = useState(true);
    return (
      <>
        <button onClick={() => setShown(true)}>again</button>
        <NewSecurityDialog
          open={shown}
          onOpenChange={(o) => {
            setShown(o);
            if (!o) closed();
          }}
          onCreate={create}
          busy={false}
          rows={ROWS}
        />
      </>
    );
  }
  render(<Page />);
  return { create, closed };
}
const box = (label: string) => screen.getByLabelText(label, { selector: "input" }) as HTMLInputElement;
const type = (label: string, value: string) => fireEvent.change(box(label), { target: { value } });
const options = () => screen.queryAllByRole("option").map((o) => o.textContent);
const press = (name: string) => fireEvent.click(screen.getByRole("button", { name }));

describe("known names", () => {
  it("lists each person once, with the group of the latest row", () => {
    const known = knownOf(ROWS, "borrower");
    expect(known.names).toEqual(["asha sample", "ashok example", "bina asher"]);
    expect(known.groupOf("  ASHA  sample ")).toBe("sample group");
    expect(known.groupOf("nobody")).toBeUndefined();
  });

  it("puts names that begin with the text first, then a later word, and at most six", () => {
    expect(suggestionsFor("ash", knownOf(ROWS, "borrower").names)).toEqual([
      "asha sample",
      "ashok example",
      "bina asher",
    ]);
    expect(suggestionsFor("sha", ["asha sample"])).toEqual([]);
    expect(suggestionsFor("Asha Sample", ["asha sample"])).toEqual([]);
    expect(suggestionsFor("a", ["a1", "a2", "a3", "a4", "a5", "a6", "a7"])).toHaveLength(6);
  });
});

describe("the entry form", () => {
  it("suggests names while typing, and the arrow keys and Enter take one with its group", () => {
    const { create } = open();
    expect(options()).toEqual([]);
    type("Borrower", "ash");
    expect(options()).toEqual(["asha sample", "ashok example", "bina asher"]);
    fireEvent.keyDown(box("Borrower"), { key: "ArrowDown" });
    fireEvent.keyDown(box("Borrower"), { key: "ArrowDown" });
    fireEvent.keyDown(box("Borrower"), { key: "Enter" });
    expect([box("Borrower").value, box("Borrower group").value]).toEqual(["ashok example", "example group"]);
    expect(options()).toEqual([]);
    expect(create).not.toHaveBeenCalled();
  });

  it("takes a name with the mouse, for the depositor too", () => {
    open();
    type("Depositor", "ze");
    fireEvent.mouseDown(within(screen.getByRole("listbox")).getByText("zed testwala"));
    expect([box("Depositor").value, box("Depositor group (optional)").value]).toEqual(["zed testwala", "zed group"]);
  });

  it("corrects a group it filled itself, and never writes over one a person typed", () => {
    open();
    type("Borrower", "asha sample");
    expect(box("Borrower group").value).toBe("sample group");
    type("Borrower", "somebody new");
    expect(box("Borrower group").value).toBe("");
    type("Borrower group", "typed group");
    type("Borrower", "asha sample");
    expect(box("Borrower group").value).toBe("typed group");
  });

  it("closes only the suggestions on Escape, then the window", () => {
    const { closed } = open();
    type("Borrower", "ash");
    fireEvent.keyDown(box("Borrower"), { key: "Escape" });
    expect(options()).toEqual([]);
    expect(closed).not.toHaveBeenCalled();
    fireEvent.keyDown(box("Borrower"), { key: "Escape" });
    expect(closed).toHaveBeenCalled();
  });

  it("Save and add another keeps the group, date and period, clears the rest and goes back to Borrower", async () => {
    const { create, closed } = open();
    type("Borrower", "asha sample");
    type("Depositor", "zed testwala");
    type("Amount (₹, whole rupees)", "5000");
    type("Giving date", "2026-11-05");
    type("Due period (months)", "3");
    type("Due date (optional)", "2027-02-05");
    press("Save and add another");
    await waitFor(() => expect(box("Borrower").value).toBe(""));
    expect(create).toHaveBeenCalledTimes(1);
    expect(closed).not.toHaveBeenCalled();
    expect(document.activeElement).toBe(box("Borrower"));
    const values = [
      "Borrower group",
      "Depositor",
      "Depositor group (optional)",
      "Amount (₹, whole rupees)",
      "Giving date",
      "Due period (months)",
      "Due date (optional)",
    ].map((label) => box(label).value);
    expect(values).toEqual(["sample group", "", "", "", "2026-11-05", "3", ""]);
    // A new person of the same group needs no group typed; a known one brings their own.
    type("Borrower", "somebody new");
    expect(box("Borrower group").value).toBe("sample group");
    type("Borrower", "ashok example");
    expect(box("Borrower group").value).toBe("example group");
  });

  it("forgets the kept group and date when the window is closed without a new entry", async () => {
    open();
    type("Borrower", "asha sample");
    type("Depositor", "zed testwala");
    type("Amount (₹, whole rupees)", "5000");
    type("Giving date", "2020-11-05");
    press("Save and add another");
    await waitFor(() => expect(box("Borrower").value).toBe(""));
    press("Cancel");
    press("again");
    expect(box("Borrower group").value).toBe("");
    expect(box("Giving date").value).not.toBe("2020-11-05");
  });

  it("keeps what was typed when the save fails", async () => {
    const { create, closed } = open(() => Promise.reject(new Error("no")));
    type("Borrower", "asha sample");
    type("Depositor", "zed testwala");
    type("Amount (₹, whole rupees)", "5000");
    press("Save and add another");
    await waitFor(() => expect(create).toHaveBeenCalled());
    expect([box("Borrower").value, box("Amount (₹, whole rupees)").value]).toEqual(["asha sample", "5000"]);
    expect(closed).not.toHaveBeenCalled();
  });

  it("starts on today's date in India", () => {
    vi.useFakeTimers({ now: new Date("2026-12-27T20:00:00Z") }); // 01:30 on the 28th in India
    open();
    expect(box("Giving date").value).toBe("2026-12-28");
  });
});
