// @vitest-environment jsdom
// Q215 to Q217: the People screen. Made-up PANs only. The stand-in server keeps the list; a sheet's
// preview is given to the panel here, because only the real server reads a sheet.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError, setPrototypeRole } from "@/api/client";
import { resetMock, setMockLatency } from "@/api/mockServer";
import * as api from "@/api/people";
import type { PanImportPreview, PanImportRow, Role } from "@/api/types";
import { RoleProvider, useRole } from "@/auth/role";
import { useEffect } from "react";
import { PanImport } from "./PanImport";
import { PeopleTab } from "./PeopleTab";
import { namesCsv, reasonText } from "./panText";

const PAN = "ABCPD1234E";
const MASK = "xxxxxxxx4E";

beforeEach(() => {
  setMockLatency(0);
  resetMock();
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  setPrototypeRole("owner");
});

/** The page as `role` sees it: the switch the demo has, set at once. */
function As({ role }: { role: Role }) {
  const { role: now, setRole } = useRole();
  useEffect(() => setRole(role), [role, setRole]);
  return now === role ? <PeopleTab /> : null;
}

async function show(role: Role = "owner") {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const { container } = render(
    <QueryClientProvider client={client}>
      <RoleProvider>
        <As role={role} />
      </RoleProvider>
    </QueryClientProvider>,
  );
  await waitFor(() => expect(container.querySelectorAll("[data-person]").length).toBeGreaterThan(2));
  const row = (i: number) => within(container.querySelectorAll<HTMLElement>("[data-person]")[i]!);
  return { client, row };
}

const press = (at: { getByRole: typeof screen.getByRole }, name: string) =>
  fireEvent.click(at.getByRole("button", { name }));
async function typePan(value: string, name = "Save") {
  fireEvent.change(await screen.findByLabelText("PAN"), { target: { value } });
  press(screen, name);
}

describe("the owner", () => {
  it("adds, shows, hides and removes a PAN; the full PAN is never in the query cache", async () => {
    const { client, row } = await show();
    press(row(0), "Add");
    await typePan("abc");
    expect((await screen.findByRole("alert")).textContent).toContain("5 letters, 4 digits");
    await typePan(PAN.toLowerCase());
    await waitFor(() => expect(row(0).getByText(MASK)).toBeTruthy());
    press(row(0), "Show");
    await waitFor(() => expect(row(0).getByText(PAN)).toBeTruthy());
    expect(
      JSON.stringify(
        client
          .getQueryCache()
          .getAll()
          .map((q) => q.state.data),
      ),
    ).not.toContain(PAN);
    press(row(0), "Hide");
    expect(row(0).getByText(MASK)).toBeTruthy();
    press(row(0), "Remove");
    press(within(await screen.findByRole("alertdialog")), "Remove");
    await waitFor(() => expect(row(0).getByText("Not added")).toBeTruthy());
    await waitFor(() => expect(screen.getByText(/Revealed by the owner/)).toBeTruthy()); // the record
  });

  it("is told when another person has the PAN, and may save it anyway", async () => {
    const { row } = await show();
    press(row(0), "Add");
    await typePan(PAN);
    await waitFor(() => expect(row(0).getByText(MASK)).toBeTruthy());
    press(row(1), "Add");
    await typePan(PAN);
    expect((await screen.findByRole("alert")).textContent).toContain("Another person");
    press(screen, "Save anyway");
    await waitFor(() => expect(row(1).getByText(MASK)).toBeTruthy());
  });
});

it("a bookkeeper adds a person or a first PAN and shows a PAN, and can do nothing else", async () => {
  const person = (await api.listPeople())[0]!;
  await api.savePan({ name: person.name, pan: PAN, row_version: null, allow_shared: false });
  const { row } = await show("bookkeeper");
  expect(
    row(0)
      .getAllByRole("button")
      .map((b) => b.textContent),
  ).toEqual(["Show"]); // no Change, no Remove
  expect(screen.queryByRole("button", { name: "Import PANs" })).toBeNull();
  press(row(0), "Show");
  await waitFor(() => expect(row(0).getByText(PAN)).toBeTruthy());
  press(row(0), "Hide");
  expect(row(0).getByText(MASK)).toBeTruthy();
  expect(screen.queryByText("PAN record")).toBeNull(); // the owner's
  expect(row(1).getByRole("button", { name: "Add" })).toBeTruthy();
  press(screen, "Add person");
  fireEvent.change(await screen.findByLabelText("Name"), { target: { value: "Made Up Person" } });
  await typePan(PAN, "Add");
  expect((await screen.findByRole("alert")).textContent).toContain("Another person");
  expect(screen.queryByRole("button", { name: "Save anyway" })).toBeNull();
  await typePan("ABCPE5678F", "Add");
  await waitFor(() => expect(screen.getByText("Neither list")).toBeTruthy());
});

it.each(["viewer"] as const)("a %s sees the mask and no buttons", async (role) => {
  const person = (await api.listPeople())[0]!;
  await api.savePan({ name: person.name, pan: PAN, row_version: null, allow_shared: false });
  const { row } = await show(role);
  expect(row(0).getByText(MASK)).toBeTruthy();
  expect(screen.queryAllByRole("button")).toEqual([]);
  expect(screen.getByText(/Only the owner and a bookkeeper can show a full PAN/)).toBeTruthy();
});

const held = (line: number, more: Partial<PanImportRow>): PanImportRow => ({
  line,
  party: "Ravi Mehtaa",
  person: "Ravi Mehta",
  pan_masked: MASK,
  reasons: ["near_name"],
  saved_masked: null,
  can_accept: true,
  ...more,
});
const PREVIEW: PanImportPreview = {
  import_id: "imp_1",
  expires_in: 1800,
  ready: [held(2, { reasons: [] })],
  held: [held(3, {}), held(4, { reasons: ["wrong_format"], pan_masked: null, can_accept: false })],
  not_found: ["Someone Else"],
  already_saved: 0,
  no_name: 0,
};

describe("the import panel", () => {
  it("saves the ready rows and only the ticked ones; a wrong format cannot be ticked", async () => {
    const commit = vi.spyOn(api, "commitPans").mockResolvedValue({ added: 2, changed: 0, left_out: 1 });
    const done = vi.fn();
    render(<PanImport preview={PREVIEW} onDone={done} />);
    expect((screen.getByLabelText("Save line 4") as HTMLInputElement).disabled).toBe(true);
    press(screen, "Save 1 PAN");
    await waitFor(() => expect(commit).toHaveBeenLastCalledWith("imp_1", []));
    fireEvent.click(screen.getByLabelText("Save line 3"));
    press(screen, "Save 2 PANs");
    await waitFor(() => expect(commit).toHaveBeenLastCalledWith("imp_1", [3]));
    await waitFor(() => expect(done).toHaveBeenCalledTimes(2));
  });

  it("stays open on a mistake the owner can mend, and closes when the preview is stale", async () => {
    const commit = vi.spyOn(api, "commitPans");
    const done = vi.fn();
    render(<PanImport preview={PREVIEW} onDone={done} />);
    const refuse = (status: number, code: string) =>
      commit.mockRejectedValueOnce(Object.assign(Object.create(ApiError.prototype), { status, code, errors: [] }));
    refuse(422, "validation_failed");
    press(screen, "Save 1 PAN");
    await waitFor(() =>
      expect((screen.getByRole("button", { name: "Save 1 PAN" }) as HTMLButtonElement).disabled).toBe(false),
    );
    expect(done).not.toHaveBeenCalled();
    refuse(409, "ledger_changed");
    press(screen, "Save 1 PAN");
    await waitFor(() => expect(done).toHaveBeenCalledTimes(1));
  });
});

it("the download has names only, and no cell Excel would run", () => {
  expect(namesCsv(["Someone Else", '=HYPERLINK("x")'])).toBe('Party\r\n"Someone Else"\r\n"\'=HYPERLINK(""x"")"\r\n');
  expect(namesCsv(["a;=1+1"])).toBe('Party\r\n"a;\'=1+1"\r\n'); // a reader with `;` starts a cell there
});

it("every reason has its own words", () => {
  const reasons = ["wrong_format", "near_name", "differs_from_saved", "two_pans_for_one_name", "pan_used_by_other"];
  const words = reasons.map((r) =>
    reasonText(held(3, { reasons: [r] as PanImportRow["reasons"], saved_masked: MASK })),
  );
  expect(new Set(words).size).toBe(5);
  expect(words.every((w) => w.length > 10)).toBe(true);
});

it("labels both boxes of Add person on screen", async () => {
  await show("bookkeeper");
  press(screen, "Add person");
  const dialog = await screen.findByRole("dialog");
  expect(within(dialog).getByText("Name").tagName).toBe("LABEL");
  expect(within(dialog).getByText("PAN").tagName).toBe("LABEL");
});

it("scrolls sideways on a narrow screen instead of squeezing the names", async () => {
  await show();
  const table = document.querySelector("table")!;
  expect(table.className).toContain("min-w-[");
  expect(table.parentElement!.className).toContain("overflow-x-auto");
});
