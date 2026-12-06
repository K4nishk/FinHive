// The signed-in session (Q96). The access token lives in this module's memory and nowhere else:
// never React state that is rendered, never localStorage, sessionStorage or a URL. The refresh token
// is an HttpOnly cookie the page cannot read; the API sets, rotates and clears it when a request
// carries `X-FinHive-Session: cookie`.
//
// A page reload starts with no token, so it asks `POST /api/auth/refresh` once (the cookie goes
// along by itself) and is signed in again without a prompt, or lands on the sign-in screen.
import { useSyncExternalStore } from "react";
import type { Role } from "@/api/types";

export type SessionStatus = "loading" | "signedOut" | "signedIn";

export interface SessionState {
  status: SessionStatus;
  /** From `GET /api/me`. There is no email and no user id on the page (Q98). */
  role: Role | null;
  /** Why the sign-in screen is showing, when it is not just "not signed in yet". */
  notice: string | null;
}

export const SESSION_HEADER = "X-FinHive-Session";
const JSON_HEADERS = { Accept: "application/json, application/problem+json", [SESSION_HEADER]: "cookie" };

let accessToken: string | null = null; // memory only
let state: SessionState = { status: "loading", role: null, notice: null };
const listeners = new Set<() => void>();
const signedOutHooks = new Set<() => void>();

function publish(next: SessionState): void {
  state = next;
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

interface AccessAnswer {
  access_token: string;
}

async function readRole(token: string): Promise<Role | null> {
  try {
    const response = await fetch("/api/me", {
      headers: { Accept: "application/json", Authorization: `Bearer ${token}` },
      cache: "no-store",
    });
    if (!response.ok) return null;
    const role = ((await response.json()) as { role?: Role }).role;
    return role ?? null;
  } catch {
    return null;
  }
}

let inFlight: Promise<boolean> | null = null;

/**
 * Trades the cookie for a new access token. One call at a time: requests that fail together share
 * it, so the cookie is rotated once. True when there is a fresh token.
 */
export function refreshOnce(): Promise<boolean> {
  inFlight ??= (async () => {
    try {
      const response = await fetch("/api/auth/refresh", { method: "POST", headers: JSON_HEADERS, cache: "no-store" });
      if (!response.ok) {
        accessToken = null;
        return false;
      }
      accessToken = ((await response.json()) as AccessAnswer).access_token;
      return true;
    } catch {
      accessToken = null;
      return false;
    }
  })().finally(() => {
    inFlight = null;
  });
  return inFlight;
}

let started: Promise<void> | null = null;

/** Page load: sign in again silently through the cookie, or show the sign-in screen. */
export function startSession(): Promise<void> {
  started ??= (async () => {
    if (!(await refreshOnce())) {
      publish({ status: "signedOut", role: null, notice: null });
      return;
    }
    const role = await readRole(accessToken ?? "");
    if (role) publish({ status: "signedIn", role, notice: null });
    else await signOut("This account cannot use FinHive.");
  })();
  return started;
}

export type SignInResult = { ok: true } | { ok: false; message: string };

function retryAfter(response: Response): string {
  const seconds = Number(response.headers.get("Retry-After"));
  return Number.isFinite(seconds) && seconds > 0 ? ` Try again in ${Math.ceil(seconds)} seconds.` : " Try again later.";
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
    return { ok: false, message: "Cannot reach FinHive. Is the desktop app running?" };
  }
  if (response.status === 401) return { ok: false, message: "Email or password is wrong." };
  if (response.status === 429) return { ok: false, message: `Too many sign-in attempts.${retryAfter(response)}` };
  if (!response.ok) return { ok: false, message: "Sign-in failed. Try again." };
  accessToken = ((await response.json()) as AccessAnswer).access_token;
  const role = await readRole(accessToken);
  if (!role) {
    await signOut(null);
    return { ok: false, message: "This account has no access to FinHive." };
  }
  started ??= Promise.resolve();
  publish({ status: "signedIn", role, notice: null });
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
}

/** A request could not be refreshed: the session is over. */
export function sessionLost(): void {
  if (state.status === "signedIn") endSession("Your session ended. Sign in again.");
}

/** Tests only: back to a page that has just loaded. */
export function resetSessionForTests(): void {
  accessToken = null;
  inFlight = null;
  started = null;
  publish({ status: "loading", role: null, notice: null });
}
