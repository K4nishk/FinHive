// @vitest-environment jsdom
// Q230: Your password and My team with Supabase sign-in. A new password starts only when Done sends it
// back with the current one; without the server's admin key nobody is added or reset here.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError, setTransportForTests } from "@/api/client";
import { AccountSettings } from "./AccountSettings";
import { ChangeTemporaryPassword } from "./ChangeTemporaryPassword";
import { failureText } from "./accountText";

const session = vi.hoisted(() => ({ signOut: vi.fn(async () => undefined) }));
vi.mock("@/auth/session", async (real) => ({ ...(await real<object>()), signOut: session.signOut }));

const OLD = "made-up-old-password";
const NEW = "plank.ocean.velvet.tundra.lime";
const STARTS =
  "Save it in your password manager now. Your new password starts when you tick “I saved it in a safe place” and click Done. If you close this first, nothing changes.";
const UNSURE = "We could not confirm the change. Try your new password first. If it does not work, use your old one.";
const NO_KEY = "To add members or reset passwords here, the server needs a Supabase secret key.";

const json = (body: unknown, status = 200) =>
  new Response(body === null ? null : JSON.stringify(body), {
    status,
    headers: { "Content-Type": status >= 400 ? "application/problem+json" : "application/json" },
  });
const problem = (status: number, code: string) =>
  json({ type: "about:blank", title: "x", status, code, detail: "server detail text" }, status);

const member = (n: number, over: object = {}) => ({
  user_id: `u-${n}`,
  user_number: n,
  email: null,
  role: "viewer",
  can_reset: false,
  active: true,
  can_switch: true,
  ...over,
});

let calls: { method: string; url: string; body: unknown }[];
let answers: Record<string, () => Response | Promise<Response>>;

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
    "GET /api/account": () => json({ user_number: 2, role: "viewer", pending_expires_at: null, sign_in: "supabase" }),
    "POST /api/account/password": () => json({ password: NEW, expires_at: null }),
    "POST /api/account/password/saved": () => json(null, 204),
    "GET /api/account/team": () => json({ members: [member(2)], can_add: false }),
    "GET /api/account/key": () => problem(404, "not_found"),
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
});

function show(node: React.ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{node}</QueryClientProvider>);
}

const posted = (url: string) => calls.filter((c) => c.method === "POST" && c.url === url);

async function makeOne() {
  fireEvent.change(await screen.findByLabelText("Current password"), { target: { value: OLD } });
  fireEvent.click(screen.getByRole("button", { name: "Make a new password" }));
  return screen.findByRole("dialog", { name: "Your new password" });
}

function saveIt() {
  fireEvent.click(screen.getByLabelText("I saved it in a safe place"));
  fireEvent.click(screen.getByRole("button", { name: "Done" }));
}

describe.each([
  ["Account settings", <AccountSettings key="a" role="viewer" />],
  ["the first sign-in page", <ChangeTemporaryPassword key="b" />],
])("your password with Supabase, on %s", (_name, page) => {
  it("says it starts at Done, sends both passwords, then signs out", async () => {
    show(page);
    const dialog = await makeOne();
    expect(within(dialog).getByText(STARTS)).toBeTruthy();
    expect(posted("/api/account/password/saved")).toHaveLength(0);
    saveIt();
    await waitFor(() => expect(session.signOut).toHaveBeenCalledWith("Sign in with your new password."));
    expect(posted("/api/account/password/saved")[0]!.body).toEqual({ current_password: OLD, new_password: NEW });
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(document.body.innerHTML).not.toContain(OLD);
    expect(document.body.textContent).not.toContain(NEW);
    expect(document.body.textContent).not.toMatch(/24 hours|waiting/);
  });
});

describe("your password with Supabase", () => {
  const page = <AccountSettings role="viewer" />;

  it("closing first changes nothing and says so", async () => {
    show(page);
    fireEvent.keyDown(await makeOne(), { key: "Escape" });
    expect((await screen.findByRole("status")).textContent).toBe(
      "You closed it before you clicked Done, so nothing changed. Your old password still works.",
    );
    expect(posted("/api/account/password/saved")).toHaveLength(0);
    expect(document.body.textContent).not.toContain(NEW);
  });

  it("holds Done and the dialog while the change runs, and sends it once", async () => {
    let finish: (r: Response) => void = () => undefined;
    answers["POST /api/account/password/saved"] = () => new Promise<Response>((resolve) => (finish = resolve));
    show(page);
    const dialog = await makeOne();
    saveIt();
    const done = screen.getByRole("button", { name: "Done" }) as HTMLButtonElement;
    expect(done.disabled).toBe(true);
    fireEvent.click(done);
    fireEvent.keyDown(dialog, { key: "Escape" });
    expect(screen.getByRole("dialog")).toBeTruthy();
    await waitFor(() => expect(posted("/api/account/password/saved")).toHaveLength(1));
    finish(json(null, 204));
    await waitFor(() => expect(session.signOut).toHaveBeenCalledTimes(1));
  });

  it.each([
    [400, "wrong_password", "The current password is wrong. If you changed it a moment ago, use the new one."],
    [
      429,
      "password_change_busy",
      "Another change of this password is running. Wait a minute, then try the new password first.",
    ],
    [429, "rate_limited", "Too many attempts. Wait a few minutes, then try again. Your old password still works."],
    [
      409,
      "password_refused",
      "That new password was not accepted. Make a new one with 24 random characters. Your old password still works.",
    ],
    [503, "signin_unavailable", UNSURE],
    [500, "password_changed_unfinished", "Your new password is set. Sign out, then sign in with it."],
    [500, "something_new", UNSURE],
    [0, "no connection", UNSURE],
  ])("a failed change (%s %s) says only what is certain", async (status, code, text) => {
    answers["POST /api/account/password/saved"] = () => {
      if (status === 0) throw new TypeError("fetch failed");
      return problem(status, code);
    };
    show(page);
    await makeOne();
    saveIt();
    expect((await screen.findByRole("alert")).textContent).toBe(text);
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(session.signOut).not.toHaveBeenCalled();
    expect(document.body.innerHTML).not.toContain(OLD);
    expect(document.body.textContent).not.toContain(NEW);
  });

  it("asks who keeps the passwords even when Make is pressed before the account has loaded", async () => {
    let first = true;
    const account = answers["GET /api/account"]!;
    answers["GET /api/account"] = () => {
      if (!first) return account();
      first = false;
      return new Promise<Response>((resolve) => setTimeout(() => resolve(account() as Response), 30));
    };
    show(page);
    expect(within(await makeOne()).getByText(STARTS)).toBeTruthy();
  });
});

describe("my team with Supabase", () => {
  const page = <AccountSettings role="owner" />;

  it("without the admin key: Add is off, one sentence says why, switching still works", async () => {
    answers["POST /api/account/team/u-2/off"] = () => json(null, 204);
    show(page);
    expect(await screen.findByText(NO_KEY)).toBeTruthy();
    expect((screen.getByRole("button", { name: "Add a member" }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.queryByRole("button", { name: "Reset password" })).toBeNull();
    expect(screen.getAllByRole("radio")).toHaveLength(2); // only Your password's own choice
    expect(screen.queryByText(/A reset works at once/)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Switch off" }));
    const box = screen.getByRole("dialog", { name: "Switch off User 2?" });
    fireEvent.change(within(box).getByLabelText("Your password"), { target: { value: OLD } });
    fireEvent.click(within(box).getByRole("button", { name: "Switch off" }));
    await waitFor(() => expect(posted("/api/account/team/u-2/off")).toHaveLength(1));
  });

  it("a member with no email is User N in the list, the question and the new password", async () => {
    answers["GET /api/account/team"] = () => json({ members: [member(3, { can_reset: true })], can_add: true });
    answers["POST /api/account/team/u-3/password"] = () => json({ password: NEW, expires_at: null });
    show(page);
    expect(await screen.findByRole("cell", { name: "User 3" })).toBeTruthy();
    expect(screen.queryByText(NO_KEY)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Reset password" }));
    const ask = screen.getByRole("dialog", { name: "Reset the password of User 3?" });
    fireEvent.change(within(ask).getByLabelText("Your password"), { target: { value: OLD } });
    fireEvent.click(within(ask).getByRole("button", { name: "Reset password" }));
    expect(await screen.findByRole("dialog", { name: "New password for User 3" })).toBeTruthy();
  });
});

describe("the new codes", () => {
  it.each([
    ["signin_unavailable", "The sign-in service did not answer. Try again in a minute."],
    ["password_refused", "That new password was not accepted. Make a new one with 24 random characters."],
    [
      "team_key_missing",
      "The server needs a Supabase secret key for this. The guide under My team shows how to do it by hand.",
    ],
    ["session_unavailable", "Could not renew the sign-in. Your session is kept. Try again."],
    ["unsupported_provider", "This server cannot do that for your kind of sign-in."],
  ])("%s", (code, text) => {
    expect(failureText(new ApiError({ type: "x", title: "t", status: 409, code }))).toBe(text);
  });
});
