// @vitest-environment jsdom
// Q243 and Q245 on the screen: what opens a locked FinHive, the idle warning, and the Lock button.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { Toaster } from "sonner";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { getActivity } from "@/api/security";
import { setTransportForTests } from "@/api/client";
import { SessionMenu } from "@/features/account/SessionMenu";
import { IdleWatch } from "./IdleWatch";
import { KeyGate } from "./KeyGates";
import { TEXT } from "./keyText";

const session = vi.hoisted(() => ({ lost: vi.fn() }));
vi.mock("@/auth/session", async (real) => ({ ...(await real<object>()), sessionLost: session.lost }));

const OPEN = { state: "open", can_lock: true, idle_minutes: 15, locked_by: null, needs_sign_in: false };
const LOCKED = {
  ...OPEN,
  state: "locked",
  can_lock: false,
  locked_by: "idle",
  key_there: true,
  needs_sign_in: true,
  replug_opens: true,
  saved_place: "E:\\FinHive key",
  reason: null,
};
let state: Record<string, unknown>;
let calls: string[];

const json = (body: unknown, status = 200) =>
  new Response(status === 204 ? null : JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });

beforeEach(() => {
  calls = [];
  session.lost.mockClear();
  globalThis.matchMedia ??= (() => ({ matches: false, addListener() {}, removeListener() {} })) as never;
  setTransportForTests((async (url: string, init: RequestInit) => {
    const route = `${init.method} ${url}`;
    calls.push(route);
    if (route === "GET /api/key/state") return json(state);
    if (route === "POST /api/key/look-again") {
      state = OPEN;
      return json(state);
    }
    if (route === "POST /api/key/lock") state = { ...LOCKED, locked_by: "manual" };
    if (route === "GET /api/security/activity") return json({ code: "key_locked", title: "x", status: 423 }, 423);
    return json(null, 204);
  }) as never);
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  setTransportForTests(null);
});

const client = () => new QueryClient({ defaultOptions: { queries: { retry: false } } });
const show = (children: React.ReactNode, c = client()) =>
  render(
    <QueryClientProvider client={c}>
      <KeyGate mock={false}>{children}</KeyGate>
      <Toaster />
    </QueryClientProvider>,
  );

describe("a locked FinHive", () => {
  it("says how to open it, and a drive that stayed in takes the password", async () => {
    state = LOCKED;
    show(<p>the ledger</p>);
    await screen.findByText(TEXT.replug);
    expect(screen.queryByText("the ledger")).toBeNull();
    expect(calls).not.toContain("POST /api/key/look-again");

    fireEvent.click(screen.getByRole("button", { name: TEXT.openWithPassword }));

    await screen.findByText("the ledger");
    expect(session.lost).toHaveBeenCalledWith(TEXT.lockedSignIn);
  });

  it("opens by itself when the drive was taken out and is back", async () => {
    state = { ...LOCKED, key_there: false, needs_sign_in: false, reason: "missing" };
    show(<p>the ledger</p>);
    await screen.findByText(TEXT.opensByItself);
    expect(calls).not.toContain("POST /api/key/look-again");

    state = { ...state, key_there: true };

    await screen.findByText("the ledger", {}, { timeout: 4000 });
    expect(session.lost).not.toHaveBeenCalled();
  });

  it("does not promise a password-free start after the third lock", async () => {
    state = { ...LOCKED, replug_opens: false };
    show(<p>the ledger</p>);
    await screen.findByText(TEXT.signInToOpen);
    expect(screen.queryByText(TEXT.replug)).toBeNull();
  });

  it("shows the next steps after Lock down", async () => {
    state = { ...LOCKED, locked_by: "lockdown", replug_opens: false };
    show(<p>the ledger</p>);
    for (const step of TEXT.lockdownSteps) expect(await screen.findByText(step)).toBeTruthy();
  });

  it("forgets the lists the page holds, as soon as one answer says it is locked", async () => {
    state = OPEN;
    const c = client();
    c.setQueryData(["securities"], ["a name"]);
    show(<p>the ledger</p>, c);
    await screen.findByText("the ledger");
    state = LOCKED;

    await expect(getActivity()).rejects.toMatchObject({ code: "key_locked" });

    await screen.findByText(TEXT.replug);
    await waitFor(() => expect(c.getQueryData(["securities"])).toBeUndefined());
  });
});

describe("the Lock button", () => {
  it("locks at once", async () => {
    state = OPEN;
    show(<SessionMenu role="viewer" onAccount={() => undefined} />);
    fireEvent.click(await screen.findByRole("button", { name: TEXT.lockNow }));
    await screen.findByText(TEXT.finhiveLocked);
  });

  it("is not there when the key has no place of its own", async () => {
    state = { ...OPEN, can_lock: false };
    show(<SessionMenu role="owner" onAccount={() => undefined} />);
    await screen.findByRole("button", { name: "Sign out" });
    expect(screen.queryByRole("button", { name: TEXT.lockNow })).toBeNull();
  });
});

describe("the idle watch", () => {
  const told = () => calls.filter((c) => c === "POST /api/key/activity").length;
  const pass = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));

  it("tells the server only while somebody is there, and warns one minute before", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    state = OPEN;
    show(<IdleWatch enabled />);
    await pass(100);
    expect(told()).toBe(1);

    await pass(60_000);
    expect(told()).toBe(1); // nobody there: the page asks the state, and that is not activity
    fireEvent.keyDown(window, { key: "a" });
    await pass(20_000);
    expect(told()).toBe(2);
    expect(screen.queryByText(TEXT.idleWarning)).toBeNull();

    await pass(14 * 60_000);
    expect(screen.getByText(TEXT.idleWarning)).toBeTruthy();
    expect(told()).toBe(2);
    fireEvent.pointerMove(window);
    await pass(1_000);
    expect(told()).toBe(3);
  });
});
