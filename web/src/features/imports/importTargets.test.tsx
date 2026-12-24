// @vitest-environment jsdom
// Q209: "Import Securities" and "Import Deposits" replace "Choose a file". The preview names its
// list, a commit fills that list only, and a dropped file is not read until a list is chosen.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeAll, beforeEach, describe, expect, it } from "vitest";
import { App } from "@/App";
import { listAllSecurities } from "@/api/securities";
import { resetMock, setMockLatency } from "@/api/mockServer";
import { RoleProvider } from "@/auth/role";
import { importDoneText } from "./ImportTab";

beforeAll(() => {
  globalThis.ResizeObserver ??= class {
    observe() {}
    unobserve() {}
    disconnect() {}
  } as unknown as typeof ResizeObserver;
});
beforeEach(() => {
  setMockLatency(0);
  resetMock();
});
afterEach(cleanup);

const HEADER = "reference_id,borrower_name,borrower_group,depositor_name,amount,giving_date,due_date\n";
const file = (row: string) => new File([HEADER + row + "\n"], "made-up.csv", { type: "text/csv" });
const NEW_ROW = ",made up borrower,grp,made up depositor,4321,2026-05-01,2026-09-01";

async function openImport() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <RoleProvider>
        <App />
      </RoleProvider>
    </QueryClientProvider>,
  );
  fireEvent.click(screen.getByTitle("Import"));
  await screen.findByRole("button", { name: "Import Deposits" });
}

const pick = (chosen: File) =>
  fireEvent.change(screen.getByLabelText("Choose a CSV file"), { target: { files: [chosen] } });
const counts = async () => ({
  securities: (await listAllSecurities()).length,
  deposits: (await listAllSecurities(undefined, "/api/deposits")).length,
});
const commit = () => fireEvent.click(screen.getByRole("button", { name: /^Commit \d+ row/ }));

describe("the two imports", () => {
  it("offers one button for each list and no unnamed one", async () => {
    await openImport();
    expect(screen.getByRole("button", { name: "Import Securities" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Choose a file" })).toBeNull();
  });

  it.each([
    ["Securities", "securities", "deposits"],
    ["Deposits", "deposits", "securities"],
  ] as const)("Import %s names its list in the preview and fills that list only", async (name, mine, other) => {
    await openImport();
    const before = await counts();
    fireEvent.click(screen.getByRole("button", { name: `Import ${name}` }));
    pick(file(NEW_ROW));
    await screen.findByRole("heading", { name: `Preview of made-up.csv for ${name}` });
    commit();
    await waitFor(async () => expect((await counts())[mine]).toBe(before[mine] + 1));
    expect((await counts())[other]).toBe(before[other]);
  });

  it("warns when the same file is chosen again, and still lets the person commit it", async () => {
    await openImport();
    fireEvent.click(screen.getByRole("button", { name: "Import Deposits" }));
    pick(file(NEW_ROW));
    await screen.findByRole("heading", { name: /^Preview of/ });
    expect(screen.queryByRole("region", { name: "Warnings" })).toBeNull();
    commit();
    fireEvent.click(await screen.findByRole("button", { name: "Import Deposits" }));
    pick(file(`${NEW_ROW}\n,twice,g,d,5,2026-05-01,\n,Twice,g,d,5,2026-05-01,`));
    const warnings = await screen.findByRole("region", { name: "Warnings" });
    expect(warnings.textContent).toMatch(/2 warnings/);
    expect(warnings.textContent).toMatch(/Line 2: The same as D\d{4}_\d{2}_\d+, which is already in the list\./);
    expect(warnings.textContent).toContain("Line 4: The same as line 3 of this file.");
    expect(screen.getByRole<HTMLButtonElement>("button", { name: "Commit 3 rows" }).disabled).toBe(false);
  });

  it("warns about a second replacement while the first still waits", async () => {
    const [deposit] = await listAllSecurities(undefined, "/api/deposits");
    const replacement = `${deposit!.reference_id},made up borrower,grp,made up depositor,4321,2026-05-01,2026-09-01`;
    await openImport();
    fireEvent.click(screen.getByRole("button", { name: "Import Deposits" }));
    pick(file(replacement));
    await screen.findByRole("heading", { name: /^Preview of/ });
    expect(screen.queryByRole("region", { name: "Warnings" })).toBeNull();
    commit();
    fireEvent.click(await screen.findByRole("button", { name: "Import Deposits" }));
    pick(file(replacement));
    expect((await screen.findByRole("region", { name: "Warnings" })).textContent).toContain(
      `Line 2: Another replacement of ${deposit!.reference_id} already waits for approval.`,
    );
  });

  it("says why a row is skipped in plain words, with no code", async () => {
    await openImport();
    fireEvent.click(screen.getByRole("button", { name: "Import Deposits" }));
    pick(file(",,grp,made up depositor,4321,2026-05-01,2026-09-01"));
    expect(await screen.findByText("A required value is empty.")).toBeTruthy();
    expect(document.body.textContent).not.toMatch(/required_blank|only a code/);
    expect(screen.queryByRole("columnheader", { name: "Code" })).toBeNull();
  });

  it("waits for a list before it reads a dropped file", async () => {
    await openImport();
    fireEvent.drop(screen.getByText(/Drop a CSV file here/).parentElement!, {
      dataTransfer: { files: [file(NEW_ROW)] },
    });
    await screen.findByText("made-up.csv: which list is it for?");
    expect(screen.queryByRole("heading", { name: /^Preview of/ })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Import Deposits" }));
    await screen.findByRole("heading", { name: "Preview of made-up.csv for Deposits" });
  });
});

describe("the deposits export", () => {
  it("holds the deposits and no securities", async () => {
    await openImport();
    fireEvent.click(screen.getByTitle("Deposits"));
    await waitFor(() => expect(document.querySelector("footer")!.textContent).toMatch(/of \d+ deposits/));
    // The grid's own button: the sidebar's has a title.
    fireEvent.click(screen.getAllByRole("button", { name: "Export" }).find((b) => !b.title)!);
    const box = (await screen.findByLabelText("Exported CSV")) as HTMLTextAreaElement;
    await waitFor(() => expect(box.value).toMatch(/\n"?D\d{4}_\d{2}_\d+"?,/));
    expect(box.value).not.toMatch(/\n"?\d{4}_\d{2}_\d{3}"?,/);
  });
});

describe("what a commit says", () => {
  const done = { skipped: 0, skipped_items: [], skipped_truncated: false };

  it("names the list it filled, after a commit that replaces a row too", () => {
    const queued = { ...done, inserted: 1, queued: 1, skipped: 1, report_id: "RPT_20261224_001", status: "pending" };
    expect(importDoneText(queued as never, "deposits")).toBe(
      "1 new deposit added. 1 replacement waits for approval as RPT_20261224_001. 1 skipped.",
    );
    expect(importDoneText({ ...queued, inserted: 2, queued: 3, skipped: 0 } as never, "securities")).toBe(
      "2 new securities added. 3 replacements wait for approval as RPT_20261224_001.",
    );
    expect(importDoneText({ ...done, inserted: 1, queued: 0 } as never, "securities")).toBe("1 new security added.");
  });
});
