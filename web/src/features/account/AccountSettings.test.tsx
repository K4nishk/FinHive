// @vitest-environment jsdom
// Lane W-ACCT (Q134 to Q153): the Account settings page. The words of each banner and failure, which
// sections each role sees, the show-once dialog (*** until Reveal, Copy, gone when closed), the own
// change that waits for "I saved it", the owner's reset, "Rotate now" signing out, the key backup
// download, and (OWASP A05) a hostile email staying text.
import { pick } from "@/test/pick";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError, setTransportForTests } from "@/api/client";
import type { KeyStatus, TeamMember } from "@/api/accountSettings";
import type { Role } from "@/api/types";
import { AccountSettings } from "./AccountSettings";
import {
  backupBanner,
  ENVIRONMENT_BANNER,
  failureText,
  keyBanner,
  MASK,
  ROTATED_NOTICE,
  ROTATION_GUIDE_URL,
} from "./accountText";

const session = vi.hoisted(() => ({ signOut: vi.fn(async () => undefined) }));
vi.mock("@/auth/session", async (real) => ({ ...(await real<object>()), signOut: session.signOut }));

const HOSTILE = "<img src=x onerror=alert(1)>";
const NEW_PASSWORD = "plank.ocean.velvet.tundra.lime";
const WORDS = "acorn.bagel.cider.dune.ember.fjord";

const json = (body: unknown, status = 200) =>
  new Response(body === null ? null : JSON.stringify(body), {
    status,
    headers: { "Content-Type": status >= 400 ? "application/problem+json" : "application/json" },
  });
const problem = (status: number, code: string) =>
  json({ type: "about:blank", title: "x", status, code, detail: "server detail text" }, status);

const TEAM: TeamMember[] = [
  {
    user_id: "u-owner",
    user_number: 1,
    email: "owner@finhive.local",
    role: "owner",
    can_reset: false,
    active: true,
    can_switch: false,
  },
  {
    user_id: "u-keeper",
    user_number: 2,
    email: "bookkeeper@finhive.local",
    role: "bookkeeper",
    can_reset: true,
    active: true,
    can_switch: true,
  },
  {
    user_id: "u-viewer",
    user_number: 3,
    email: HOSTILE,
    role: "viewer",
    can_reset: true,
    active: false,
    can_switch: true,
  },
];
const KEY: KeyStatus = {
  source: "file",
  version: 1,
  rotated_on: null,
  due_on: "2027-03-15",
  banner: null,
  backup_exported_on: null,
  backup_due: false,
  backup_outdated: false,
};

let calls: { method: string; url: string; body: unknown }[];
let answers: Record<string, () => Response>;

beforeAll(() => {
  globalThis.ResizeObserver ??= class {
    observe() {}
    unobserve() {}
    disconnect() {}
  } as unknown as typeof ResizeObserver;
});

beforeEach(() => {
  calls = [];
  session.signOut.mockClear();
  answers = {
    "GET /api/account": () => json({ user_number: 2, role: "bookkeeper", pending_expires_at: null }),
    "POST /api/account/password": () => json({ password: NEW_PASSWORD, expires_at: "2026-12-16T10:00:00Z" }),
    "POST /api/account/password/saved": () => json(null, 204),
    "GET /api/account/team": () => json({ members: TEAM }),
    "POST /api/account/team/u-keeper/password": () => json({ password: NEW_PASSWORD, expires_at: null }),
    "GET /api/account/key": () => json(KEY),
    "POST /api/account/key/rotate": () => json({ version: 2, rotated_on: "2026-12-15" }),
    "POST /api/account/key/backup": () =>
      json({ filename: "finhive-key-backup-2026-12-15.json", passphrase: WORDS, file_text: '{"format":"x"}' }),
    "POST /api/account/key/backup/saved": () => json(null, 204),
  };
  setTransportForTests(async (url, init = {}) => {
    const method = init.method ?? "GET";
    calls.push({ method, url: String(url), body: init.body ? JSON.parse(String(init.body)) : undefined });
    const answer = answers[`${method} ${url}`];
    return answer ? answer() : problem(404, "not_found");
  });
});
afterEach(() => {
  cleanup();
  setTransportForTests(null);
  vi.unstubAllGlobals();
});

function show(role: Role) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <AccountSettings role={role} />
    </QueryClientProvider>,
  );
}

const posted = (url: string) => calls.filter((c) => c.method === "POST" && c.url === url);

describe("the words", () => {
  it("shows the key banner from 14 days before, when overdue, and for a key from .env", () => {
    expect(keyBanner({ banner: null, due_on: "2027-03-15" })).toBeNull();
    expect(keyBanner({ banner: "due_soon", due_on: "2027-03-15" })?.text).toBe(
      `The encryption key is due for rotation on ${new Date("2027-03-15T00:00:00").toLocaleDateString("en-IN")}.`,
    );
    expect(keyBanner({ banner: "overdue", due_on: "2027-03-15" })).toEqual({
      tone: "warning",
      text: "The encryption key is overdue for rotation. Rotate it now under Account settings.",
      guide: true,
    });
    expect(ENVIRONMENT_BANNER).toBe("Your key is set in .env");
    expect(keyBanner({ banner: "environment", due_on: null })?.text.startsWith("Your key is set in .env.")).toBe(true);
  });

  it("links every key banner to the plain-words page (Q141, Q142, Q148)", () => {
    expect(ROTATION_GUIDE_URL).toBe(
      "https://github.com/K4nishk/FinHive/blob/development/docs/security/key-rotation.md",
    );
    for (const banner of ["due_soon", "overdue", "environment"] as const) {
      expect(keyBanner({ banner, due_on: "2027-03-15" })?.guide).toBe(true);
    }
    expect(backupBanner({ backup_due: true })?.guide).toBe(true);
  });

  it("asks for a fresh key backup after a rotation, and only then (Q149)", () => {
    expect(backupBanner({ backup_due: false })).toBeNull();
    expect(backupBanner({ backup_due: true })).toEqual({
      tone: "warning",
      text: "The encryption key was rotated. Download a new key backup under Account settings: the old one cannot open the new key.",
      guide: true,
    });
  });

  it("says one plain sentence per failure and never the server's detail", () => {
    const err = (status: number, code: string) => new ApiError({ type: "x", title: "t", status, code });
    expect(failureText(err(400, "wrong_password"))).toBe("The current password is wrong.");
    expect(failureText(err(429, "rate_limited"))).toBe("Too many attempts. Wait a few minutes, then try again.");
    expect(failureText(err(503, "backup_failed"))).toContain("Nothing changed");
    expect(failureText(err(409, "another_finhive_open"))).toBe("Close the other FinHive first, then try again.");
    expect(failureText(err(500, "something_new"))).toBe("That did not work. Try again.");
    expect(failureText(new TypeError("fetch failed"))).toBe("FinHive could not be reached. Try again.");
  });
});

describe("what each role sees", () => {
  it.each(["bookkeeper", "viewer"] as const)("a %s sees only their own settings", async (role) => {
    show(role);
    expect(await screen.findByText("You are user 2 (bookkeeper).")).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Your password" })).toBeTruthy();
    expect(screen.queryByRole("heading", { name: "My team" })).toBeNull();
    expect(screen.queryByRole("heading", { name: "Encryption key" })).toBeNull();
    expect(calls.map((c) => c.url)).toEqual(["/api/me/preferences", "/api/account"]);
  });

  it("the owner sees the three sections", async () => {
    show("owner");
    for (const name of ["Your password", "My team", "Encryption key"]) {
      expect(await screen.findByRole("heading", { name })).toBeTruthy();
    }
  });
});

describe("your password", () => {
  async function makeOne() {
    show("bookkeeper");
    const current = (await screen.findByLabelText("Current password")) as HTMLInputElement;
    fireEvent.change(current, { target: { value: "old-password-123" } });
    fireEvent.click(screen.getByLabelText("24 random characters"));
    fireEvent.click(screen.getByRole("button", { name: "Make a new password" }));
    await screen.findByRole("dialog", { name: "Your new password" });
    return current;
  }

  it("shows the new password once, masked until Reveal, and clears the typed one", async () => {
    const writeText = vi.fn(async () => undefined);
    vi.stubGlobal("navigator", { clipboard: { writeText } });
    const current = await makeOne();
    expect(posted("/api/account/password")[0]!.body).toEqual({ current_password: "old-password-123", kind: "random" });
    expect(current.value).toBe("");
    const secret = screen.getByLabelText("New password");
    expect(secret.textContent).toBe(MASK);
    expect(document.body.textContent).not.toContain(NEW_PASSWORD);
    fireEvent.click(screen.getByRole("button", { name: "Reveal" }));
    expect(secret.textContent).toBe(NEW_PASSWORD);
    fireEvent.click(screen.getByRole("button", { name: "Copy" }));
    await waitFor(() => expect(writeText).toHaveBeenCalledWith(NEW_PASSWORD));
    expect(await screen.findByText("Copied. Paste it into your password manager now.")).toBeTruthy();
  });

  it("waits for 'I saved it' before Done, then confirms and drops the password from the page", async () => {
    await makeOne();
    const done = screen.getByRole("button", { name: "Done" }) as HTMLButtonElement;
    expect(done.disabled).toBe(true);
    fireEvent.click(screen.getByLabelText("I saved it in a safe place"));
    expect(done.disabled).toBe(false);
    fireEvent.click(done);
    await waitFor(() => expect(posted("/api/account/password/saved")).toHaveLength(1));
    expect(await screen.findByText(/Sign in with your new password once/)).toBeTruthy();
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(document.body.textContent).not.toContain(NEW_PASSWORD);
    fireEvent.click(screen.getByRole("button", { name: "Sign out now" }));
    expect(session.signOut).toHaveBeenCalledWith("Sign in with your new password.");
  });

  it("closing the dialog without saving confirms nothing and says it will not work", async () => {
    await makeOne();
    fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
    expect(await screen.findByText(/You closed it before you saved it/)).toBeTruthy();
    expect(posted("/api/account/password/saved")).toHaveLength(0);
    expect(document.body.textContent).not.toContain(NEW_PASSWORD);
  });

  it("a wrong current password says so and keeps the session", async () => {
    answers["POST /api/account/password"] = () => problem(400, "wrong_password");
    show("bookkeeper");
    fireEvent.change(await screen.findByLabelText("Current password"), { target: { value: "nope-nope-nope" } });
    fireEvent.click(screen.getByRole("button", { name: "Make a new password" }));
    expect((await screen.findByRole("alert")).textContent).toBe("The current password is wrong.");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(session.signOut).not.toHaveBeenCalled();
    expect(document.body.textContent).not.toContain("server detail text");
  });

  it("says when a new password is waiting for its first sign-in", async () => {
    answers["GET /api/account"] = () =>
      json({ user_number: 2, role: "bookkeeper", pending_expires_at: "2026-12-16T10:00:00Z" });
    show("bookkeeper");
    expect((await screen.findByTestId("pending-note")).textContent).toContain("A new password is waiting.");
  });
});

describe("team passwords (owner)", () => {
  it("offers a reset only where the server allows one, asks for the owner's password, and shows the new one once", async () => {
    show("owner");
    await screen.findByText("bookkeeper@finhive.local");
    expect(screen.getAllByRole("button", { name: "Reset password" })).toHaveLength(2); // not the owner
    fireEvent.click(screen.getAllByRole("button", { name: "Reset password" })[0]!);
    const confirm = await screen.findByRole("dialog", { name: "Reset the password of bookkeeper@finhive.local?" });
    const go = within(confirm).getByRole("button", { name: "Reset password" }) as HTMLButtonElement;
    expect(go.disabled).toBe(true); // Q182: the owner's own password first
    fireEvent.change(within(confirm).getByLabelText("Your password"), { target: { value: "owner-pass-123" } });
    fireEvent.click(go);
    await screen.findByRole("dialog", { name: "New password for bookkeeper@finhive.local" });
    expect(posted("/api/account/team/u-keeper/password")[0]!.body).toEqual({
      current_password: "owner-pass-123",
      kind: "words",
    });
    expect(document.body.innerHTML).not.toContain("owner-pass-123");
    expect(screen.getByLabelText("New password").textContent).toBe(MASK);
    fireEvent.click(screen.getByRole("button", { name: "Close" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(document.body.textContent).not.toContain(NEW_PASSWORD);
  });

  it("a wrong owner password refuses the reset and shows no new password (Q182)", async () => {
    answers["POST /api/account/team/u-keeper/password"] = () => problem(400, "wrong_password");
    show("owner");
    await screen.findByText("bookkeeper@finhive.local");
    fireEvent.click(screen.getAllByRole("button", { name: "Reset password" })[0]!);
    const confirm = await screen.findByRole("dialog", { name: /Reset the password of/ });
    fireEvent.change(within(confirm).getByLabelText("Your password"), { target: { value: "wrong-wrong" } });
    fireEvent.click(within(confirm).getByRole("button", { name: "Reset password" }));
    expect((await screen.findByRole("alert")).textContent).toBe("The current password is wrong.");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(session.signOut).not.toHaveBeenCalled();
  });

  it("keeps a hostile email as text (OWASP A05)", async () => {
    show("owner");
    expect(await screen.findByText(HOSTILE)).toBeTruthy();
    expect(document.querySelector("img")).toBeNull();
  });
});

describe("encryption key (owner)", () => {
  it("shows the status and, after confirming Rotate now, signs out with the notice", async () => {
    answers["GET /api/account/key"] = () => json({ ...KEY, banner: "overdue" });
    show("owner");
    expect((await screen.findByText(/overdue for rotation/)).textContent).toContain("Rotate it now");
    expect(screen.getByText("Not yet")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Rotate now" }));
    const confirm = await screen.findByRole("alertdialog");
    expect(confirm.textContent).toContain("Every FinHive Web session ends, yours too");
    expect(posted("/api/account/key/rotate")).toHaveLength(0);
    fireEvent.click(screen.getAllByRole("button", { name: "Rotate now" }).at(-1)!);
    await waitFor(() => expect(session.signOut).toHaveBeenCalledWith(ROTATED_NOTICE));
    expect(posted("/api/account/key/rotate")).toHaveLength(1);
  });

  it("after a rotation the page asks for a fresh key backup next to the download button", async () => {
    answers["GET /api/account/key"] = () => json({ ...KEY, version: 2, rotated_on: "2026-12-15", backup_due: true });
    show("owner");
    expect((await screen.findByText(/Download a new key backup under Account settings/)).getAttribute("role")).toBe(
      "status",
    );
    expect(screen.getByRole("link", { name: "How key rotation works" })).toBeTruthy();
  });

  it.each([
    [true, /^10\/12\/2026\. This backup is for the old key: it does not open the ledger as it is now\.$/],
    [false, /^10\/12\/2026$/],
  ])("the last key backup says when it is for the old key (%s)", async (old, shown) => {
    answers["GET /api/account/key"] = () =>
      json({ ...KEY, version: 2, backup_exported_on: "2026-12-10", backup_outdated: old });
    show("owner");
    expect((await screen.findByText("Last key backup")).nextElementSibling!.textContent).toMatch(shown);
  });

  it("a failed rotation says why and keeps the session", async () => {
    answers["POST /api/account/key/rotate"] = () => problem(503, "backup_failed");
    show("owner");
    await screen.findByText("Not yet"); // the status has loaded: the button is enabled
    fireEvent.click(screen.getByRole("button", { name: "Rotate now" }));
    fireEvent.click((await screen.findAllByRole("button", { name: "Rotate now" })).at(-1)!);
    expect((await screen.findByRole("alert")).textContent).toContain("could not be backed up");
    expect(session.signOut).not.toHaveBeenCalled();
  });

  it("a rotation whose re-encryption failed says the new key is in place and to restart (review N2)", async () => {
    answers["POST /api/account/key/rotate"] = () => problem(503, "reencrypt_pending");
    show("owner");
    await screen.findByText("Not yet");
    fireEvent.click(screen.getByRole("button", { name: "Rotate now" }));
    fireEvent.click((await screen.findAllByRole("button", { name: "Rotate now" })).at(-1)!);
    expect((await screen.findByRole("alert")).textContent).toBe(
      "The new key is in place; restart FinHive to finish moving the ledger to it.",
    );
    expect(session.signOut).not.toHaveBeenCalled();
  });

  it("a wrong owner password refuses the key backup: no file, no words (Q182)", async () => {
    answers["POST /api/account/key/backup"] = () => problem(400, "wrong_password");
    const clicks = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => undefined);
    show("owner");
    await screen.findByText("Never");
    fireEvent.click(screen.getByRole("button", { name: "Download key backup" }));
    const ask = await screen.findByRole("dialog", { name: "Download a key backup" });
    fireEvent.change(within(ask).getByLabelText("Your password"), { target: { value: "wrong-wrong" } });
    fireEvent.click(within(ask).getByRole("button", { name: "Download" }));
    expect((await screen.findByRole("alert")).textContent).toBe("The current password is wrong.");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(clicks).not.toHaveBeenCalled();
    clicks.mockRestore();
  });

  it("cancelling the password question sends nothing (Q182)", async () => {
    show("owner");
    await screen.findByText("Never");
    fireEvent.click(screen.getByRole("button", { name: "Download key backup" }));
    const ask = await screen.findByRole("dialog", { name: "Download a key backup" });
    fireEvent.click(within(ask).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(posted("/api/account/key/backup")).toHaveLength(0);
  });

  it("a key from .env shows its banner and cannot be rotated or exported here", async () => {
    answers["GET /api/account/key"] = () =>
      json({ ...KEY, source: "environment", due_on: null, banner: "environment" });
    show("owner");
    expect((await screen.findByText(/Your key is set in \.env/)).textContent).toContain("change it there by hand");
    expect((screen.getByRole("button", { name: "Rotate now" }) as HTMLButtonElement).disabled).toBe(true);
    expect((screen.getByRole("button", { name: "Download key backup" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("downloads the key backup and shows its passphrase once", async () => {
    const created: Blob[] = [];
    vi.stubGlobal("URL", {
      ...URL,
      createObjectURL: (blob: Blob) => {
        created.push(blob);
        return "blob:backup";
      },
      revokeObjectURL: () => undefined,
    });
    const clicks = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => undefined);
    show("owner");
    await screen.findByText("Never");
    fireEvent.click(screen.getByRole("button", { name: "Download key backup" }));
    const ask = await screen.findByRole("dialog", { name: "Download a key backup" });
    expect(posted("/api/account/key/backup")).toHaveLength(0); // Q182: the owner's password first
    fireEvent.change(within(ask).getByLabelText("Your password"), { target: { value: "owner-pass-123" } });
    fireEvent.click(within(ask).getByRole("button", { name: "Download" }));
    await screen.findByRole("dialog", { name: "Key backup passphrase" });
    expect(posted("/api/account/key/backup")[0]!.body).toEqual({ current_password: "owner-pass-123" });
    expect(document.body.innerHTML).not.toContain("owner-pass-123");
    expect(created).toHaveLength(1);
    expect(await created[0]!.text()).toBe('{"format":"x"}');
    expect(clicks).toHaveBeenCalledTimes(1);
    expect(screen.getByLabelText("Passphrase").textContent).toBe(MASK);
    const done = screen.getByRole("button", { name: "Done" }) as HTMLButtonElement;
    expect(done.disabled).toBe(true);
    expect(posted("/api/account/key/backup/saved")).toHaveLength(0); // downloaded is not saved
    fireEvent.click(screen.getByLabelText("I wrote down the 6 words"));
    fireEvent.click(done);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(posted("/api/account/key/backup/saved")).toHaveLength(1); // Q183: only Done says so
    expect(document.body.textContent).not.toContain(WORDS);
    clicks.mockRestore();
  });

  it("closing the passphrase dialog without Done does not count the backup as saved (review N4)", async () => {
    vi.stubGlobal("URL", { ...URL, createObjectURL: () => "blob:backup", revokeObjectURL: () => undefined });
    const clicks = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => undefined);
    show("owner");
    await screen.findByText("Never");
    fireEvent.click(screen.getByRole("button", { name: "Download key backup" }));
    const ask = await screen.findByRole("dialog", { name: "Download a key backup" });
    fireEvent.change(within(ask).getByLabelText("Your password"), { target: { value: "owner-pass-123" } });
    fireEvent.click(within(ask).getByRole("button", { name: "Download" }));
    const dialog = await screen.findByRole("dialog", { name: "Key backup passphrase" });
    fireEvent.keyDown(dialog, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(posted("/api/account/key/backup/saved")).toHaveLength(0);
    expect(document.body.textContent).not.toContain(WORDS);
    clicks.mockRestore();
  });
});

describe("the app-wide key banner (owner)", () => {
  async function banner(status: Partial<KeyStatus>) {
    answers["GET /api/account/key"] = () => json({ ...KEY, ...status });
    const onOpen = vi.fn();
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const { KeyBanner } = await import("./KeyBanner");
    render(
      <QueryClientProvider client={client}>
        <KeyBanner onOpen={onOpen} />
      </QueryClientProvider>,
    );
    await waitFor(() =>
      expect(calls.map((c) => c.url)).toEqual(["/api/account/key", "/api/key", "/api/security/activity"]),
    );
    return onOpen;
  }

  it("shows when the rotation is due soon or overdue, and opens Account settings", async () => {
    const onOpen = await banner({ banner: "due_soon" });
    expect((await screen.findByRole("status")).textContent).toContain("due for rotation on");
    fireEvent.click(screen.getByRole("button", { name: "Account settings" }));
    expect(onOpen).toHaveBeenCalledTimes(1);
  });

  it("links the banner to the plain-words page in a new tab", async () => {
    await banner({ banner: "overdue" });
    const link = (await screen.findByRole("link", { name: "How key rotation works" })) as HTMLAnchorElement;
    expect(link.href).toBe(ROTATION_GUIDE_URL);
    expect(link.target).toBe("_blank");
    expect(link.rel).toBe("noopener noreferrer");
  });

  it("asks for a fresh key backup after a rotation, with no rotation banner due", async () => {
    const onOpen = await banner({ banner: null, backup_due: true });
    expect((await screen.findByRole("status")).textContent).toContain("Download a new key backup");
    fireEvent.click(screen.getByRole("button", { name: "Account settings" }));
    expect(onOpen).toHaveBeenCalledTimes(1);
  });

  it.each([null, "environment"] as const)("shows nothing for banner %s", async (value) => {
    await banner({ banner: value });
    await new Promise((r) => setTimeout(r, 20));
    expect(screen.queryByRole("status")).toBeNull();
    expect(screen.queryByRole("button", { name: "Account settings" })).toBeNull();
  });
});

describe("my team (Q226)", () => {
  it("adds a member and shows the temporary password once, with Copy", async () => {
    answers["POST /api/account/team"] = () => json({ password: NEW_PASSWORD, expires_at: null }, 201);
    show("owner");
    fireEvent.click(await screen.findByRole("button", { name: "Add a member" }));
    const form = screen.getByRole("dialog");
    fireEvent.change(within(form).getByLabelText("Their email"), { target: { value: "new@finhive.local" } });
    pick("Their role", "bookkeeper");
    fireEvent.change(within(form).getByLabelText("Your password"), { target: { value: "my-own-password" } });
    fireEvent.click(within(form).getByRole("button", { name: "Add member" }));
    const once = await screen.findByRole("dialog", { name: "New password for new@finhive.local" });
    expect(within(once).getByRole("button", { name: "Copy" })).toBeTruthy();
    expect(within(once).getByLabelText("New password").textContent).toBe(MASK);
    expect(posted("/api/account/team")[0]!.body).toEqual({
      email: "new@finhive.local",
      role: "bookkeeper",
      current_password: "my-own-password",
      kind: "words",
    });
    fireEvent.click(within(once).getByRole("button", { name: "Close" }));
    expect(document.body.textContent).not.toContain(NEW_PASSWORD);
  });

  it("says so when the email has an account", async () => {
    answers["POST /api/account/team"] = () => problem(409, "email_exists");
    show("owner");
    fireEvent.click(await screen.findByRole("button", { name: "Add a member" }));
    const form = screen.getByRole("dialog");
    fireEvent.change(within(form).getByLabelText("Their email"), { target: { value: "new@finhive.local" } });
    fireEvent.change(within(form).getByLabelText("Your password"), { target: { value: "my-own-password" } });
    fireEvent.click(within(form).getByRole("button", { name: "Add member" }));
    expect((await screen.findByRole("alert")).textContent).toBe("That email already has an account.");
  });

  it("switches off only after the confirm box", async () => {
    answers["POST /api/account/team/u-keeper/off"] = () => json(null, 204);
    show("owner");
    fireEvent.click(await screen.findByRole("button", { name: "Switch off" }));
    expect(posted("/api/account/team/u-keeper/off")).toHaveLength(0);
    const box = screen.getByRole("dialog");
    fireEvent.change(within(box).getByLabelText("Your password"), { target: { value: "my-own-password" } });
    fireEvent.click(within(box).getByRole("button", { name: "Switch off" }));
    await waitFor(() => expect(posted("/api/account/team/u-keeper/off")).toHaveLength(1));
    expect(posted("/api/account/team/u-keeper/off")[0]!.body).toEqual({ current_password: "my-own-password" });
    expect(screen.getByRole("button", { name: "Switch on" })).toBeTruthy();
  });

  it("shows a bookkeeper no team, as before", async () => {
    show("bookkeeper");
    await screen.findByRole("heading", { name: "Your password" });
    expect(screen.queryByRole("button", { name: "Add a member" })).toBeNull();
    expect(calls.some((c) => c.url === "/api/account/team")).toBe(false);
  });
});
