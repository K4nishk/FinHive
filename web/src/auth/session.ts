// The signed-in session (Q96). The access token lives in this module's memory and nowhere else:
// never React state that is rendered, never localStorage, sessionStorage or a URL. The refresh token
// is an HttpOnly cookie the page cannot read; the API sets, rotates and clears it when a request
// carries `X-FinHive-Session: cookie`.
//
// A page reload starts with no token, so it asks `POST /api/auth/refresh` once (the cookie goes
// along by itself) and is signed in again without a prompt, or lands on the sign-in screen.
//
// The session ends only when the server says so: a 401 from refresh (the cookie is unknown, used,
// expired or gone) or a 403 from `/api/me` (the account may not use FinHive). A network error, a 429
// or a 5xx keeps the session and asks the person to try again (review N3, N4).
//
// Tabs share the cookie, so they tell each other (a `BroadcastChannel`): sign out in one tab signs
// every tab out and empties its token and cache; a sign-in in one tab makes the others read their
// role again (review S3, N5).
import { useSyncExternalStore } from "react";
import type { Role } from "@/api/types";

export type SessionStatus = "loading" | "signedOut" | "signedIn" | "unavailable";

export interface SessionState {
  status: SessionStatus;
  /** From `GET /api/me`. There is no email and no user id on the page (Q98). */
  role: Role | null;
  /** Why the sign-in screen is showing, when it is not just "not signed in yet". */
  notice: string | null;
  /** From `GET /api/me` (Q226): a temporary password, so only the change screen shows. */
  mustChangePassword?: boolean;
}

/** What the page says when the server could not be asked. The session is kept. */
export const TRY_AGAIN = "FinHive could not be reached to check your sign-in. Your session is kept. Try again.";

export const SESSION_HEADER = "X-FinHive-Session";
const JSON_HEADERS = { Accept: "application/json, application/problem+json", [SESSION_HEADER]: "cookie" };

let accessToken: string | null = null; // memory only
let mustChange = false; // the last answer of `/api/me`
let state: SessionState = { status: "loading", role: null, notice: null };
const listeners = new Set<() => void>();
const signedOutHooks = new Set<() => void>();

function publish(next: SessionState): void {
  state = next.status === "signedIn" && mustChange ? { ...next, mustChangePassword: true } : next;
  listeners.forEach((listener) => listener());
}

export const getSessionState = (): SessionState => state;
export const getAccessToken = (): string | null => accessToken;

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function useSession(): SessionState {
  return useSyncExternalStore(subscribe, getSessionState, getSessionState);
}

/** Runs when the session ends (sign-out or a refresh that failed): the page clears what it holds. */
export function onSignedOut(hook: () => void): () => void {
  signedOutHooks.add(hook);
  return () => signedOutHooks.delete(hook);
}

function endSession(notice: string | null): void {
  accessToken = null;
  publish({ status: "signedOut", role: null, notice });
  signedOutHooks.forEach((hook) => hook());
}

// --- the other tabs ---------------------------------------------------------------------------

const CHANNEL_NAME = "finhive-session";
type TabMessage = { type: "signed-out" } | { type: "signed-in" };
export interface TabChannel {
  postMessage(message: TabMessage): void;
  onmessage: ((event: { data: unknown }) => void) | null;
  close(): void;
}
let channel: TabChannel | null = null;

/** Opens the channel to the other tabs. Tests pass their own; `null` closes it. */
export function connectChannel(make: (() => TabChannel) | null): void {
  channel?.close();
  channel = null;
  if (!make) return;
  try {
    channel = make();
    channel.onmessage = (event) => void onTabMessage(event.data);
  } catch {
    channel = null; // no channel: tabs just do not hear each other
  }
}

function ensureChannel(): void {
  if (channel || typeof BroadcastChannel === "undefined") return;
  connectChannel(() => new BroadcastChannel(CHANNEL_NAME) as unknown as TabChannel);
}

function tell(message: TabMessage): void {
  try {
    channel?.postMessage(message);
  } catch {
    // A closed channel is no reason to fail a sign-out.
  }
}

async function onTabMessage(data: unknown): Promise<void> {
  const type = (data as { type?: unknown } | null)?.type;
  if (type === "signed-out") {
    if (state.status !== "signedOut") endSession("You signed out in another tab.");
  } else if (type === "signed-in" && state.status !== "loading") {
    // Another tab signed in, maybe as someone else: the cookie in the shared jar is theirs now.
    if ((await refreshOnce()) !== "ok") return;
    const answer = await readRole(accessToken ?? "");
    if (answer !== "forbidden" && answer !== "unavailable") publish({ status: "signedIn", role: answer, notice: null });
  }
}

interface AccessAnswer {
  access_token: string;
}

/** The role, or why there is none: "forbidden" (403: the account may not use FinHive) or "unavailable". */
async function readRole(token: string): Promise<Role | "forbidden" | "unavailable"> {
  try {
    const response = await fetch("/api/me", {
      headers: { Accept: "application/json", Authorization: `Bearer ${token}` },
      cache: "no-store",
    });
    if (response.status === 403) return "forbidden";
    if (!response.ok) return "unavailable";
    const me = (await response.json()) as { role?: Role; must_change?: boolean };
    mustChange = me.must_change === true;
    return me.role ?? "unavailable";
  } catch {
    return "unavailable";
  }
}

/** "ok": a fresh token. "refused": the server says the cookie is no good (401). "unavailable": no answer. */
export type RefreshResult = "ok" | "refused" | "unavailable";

let inFlight: Promise<RefreshResult> | null = null;

/**
 * Trades the cookie for a new access token. One call at a time: requests that fail together share
 * it, so the cookie is rotated once. Only a 401 means the session is over; a network error, a 429
 * (the shared body limit) or a 5xx (503 `signin_unavailable` too) leaves the cookie as it was, so
 * the caller may try again.
 */
export function refreshOnce(): Promise<RefreshResult> {
  inFlight ??= (async (): Promise<RefreshResult> => {
    try {
      const response = await fetch("/api/auth/refresh", { method: "POST", headers: JSON_HEADERS, cache: "no-store" });
      if (response.status === 401) {
        accessToken = null;
        return "refused";
      }
      if (!response.ok) return "unavailable";
      accessToken = ((await response.json()) as AccessAnswer).access_token;
      return "ok";
    } catch {
      return "unavailable";
    }
  })().finally(() => {
    inFlight = null;
  });
  return inFlight;
}

let started: Promise<void> | null = null;

/** Page load: sign in again silently through the cookie, or show the sign-in screen. */
export function startSession(): Promise<void> {
  ensureChannel();
  started ??= (async () => {
    const refreshed = await refreshOnce();
    if (refreshed === "refused") {
      publish({ status: "signedOut", role: null, notice: null });
      return;
    }
    if (refreshed === "unavailable") {
      publish({ status: "unavailable", role: null, notice: TRY_AGAIN });
      return;
    }
    const role = await readRole(accessToken ?? "");
    if (role === "forbidden") await signOut("This account cannot use FinHive.");
    else if (role === "unavailable") publish({ status: "unavailable", role: null, notice: TRY_AGAIN });
    else publish({ status: "signedIn", role, notice: null });
  })();
  return started;
}

/** The "try again" of the screen that says the server could not be reached. */
export function retrySession(): Promise<void> {
  started = null;
  publish({ status: "loading", role: null, notice: null });
  return startSession();
}

export type SignInResult = { ok: true } | { ok: false; message: string };

function retryAfter(response: Response): string {
  const seconds = Number(response.headers.get("Retry-After"));
  return Number.isFinite(seconds) && seconds > 0 ? ` Try again in ${Math.ceil(seconds)} seconds.` : " Try again later.";
}

async function problemCode(response: Response): Promise<unknown> {
  try {
    return ((await response.json()) as { code?: unknown }).code;
  } catch {
    return undefined;
  }
}

export async function signIn(email: string, password: string): Promise<SignInResult> {
  let response: Response;
  try {
    response = await fetch("/api/auth/token", {
      method: "POST",
      headers: { ...JSON_HEADERS, "Content-Type": "application/json" },
      body: JSON.stringify({ email, password }),
      cache: "no-store",
    });
  } catch {
    return { ok: false, message: "Cannot reach FinHive. Is it still running?" };
  }
  if (response.status === 401) return { ok: false, message: "Email or password is wrong." };
  if (response.status === 429) return { ok: false, message: `Too many sign-in attempts.${retryAfter(response)}` };
  if (response.status === 503 && (await problemCode(response)) === "signin_unavailable") {
    return { ok: false, message: "The sign-in service did not answer. Wait a minute, then try again." };
  }
  if (!response.ok) return { ok: false, message: "Sign-in failed. Try again." };
  accessToken = ((await response.json()) as AccessAnswer).access_token;
  const role = await readRole(accessToken);
  if (role === "forbidden") {
    await signOut(null);
    return { ok: false, message: "This account has no access to FinHive." };
  }
  if (role === "unavailable") {
    accessToken = null; // the cookie stays: a reload signs in again once the server answers
    return { ok: false, message: "Signed in, but FinHive could not be reached to read your role. Try again." };
  }
  started ??= Promise.resolve();
  ensureChannel();
  publish({ status: "signedIn", role, notice: null });
  tell({ type: "signed-in" });
  return { ok: true };
}

/** Revokes the refresh token and clears the cookie, then drops everything the page holds. */
export async function signOut(notice: string | null = null): Promise<void> {
  try {
    await fetch("/api/auth/sign-out", { method: "POST", headers: JSON_HEADERS, cache: "no-store" });
  } catch {
    // Offline: the page still forgets its token. The cookie ends when the server next sees it.
  }
  endSession(notice);
  tell({ type: "signed-out" });
}

/** A request could not be refreshed: the session is over. */
export function sessionLost(notice = "Your session ended. Sign in again."): void {
  if (state.status === "signedIn") endSession(notice);
}

/** Tests only: back to a page that has just loaded. */
export function resetSessionForTests(): void {
  connectChannel(null);
  accessToken = null;
  inFlight = null;
  started = null;
  publish({ status: "loading", role: null, notice: null });
}
