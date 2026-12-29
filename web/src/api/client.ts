import { getAccessToken, refreshOnce, sessionLost } from "@/auth/session";
import { API_MOCK } from "./mode";
import type { ApprovalConflicts, Problem, Role } from "./types";

export { API_MOCK };

/** A non-2xx answer, parsed from problem+json. `code` is what callers branch on. */
export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  /** 409 `edit_conflict` carries the row's current version and nothing else (W0). */
  readonly currentVersion: number | null;
  /** 409 `approval_conflicts` and `securities_not_active`: reference ids and report ids only. */
  readonly conflicts: ApprovalConflicts | null;
  /** 422 `validation_failed`: where and why, as codes (never the rejected value). */
  readonly errors: { loc: (string | number)[]; code: string }[];

  constructor(problem: Problem & { conflicts?: ApprovalConflicts | null }) {
    super(problem.title);
    this.status = problem.status;
    this.code = problem.code;
    this.currentVersion = problem.current_version ?? null;
    this.conflicts = problem.conflicts ?? null;
    this.errors = problem.errors ?? [];
  }
}

/** The `code` of the error `request()` throws when the session could not be renewed but is still good. */
export const SESSION_UNAVAILABLE = "session_unavailable";

// The access token is the session's (auth/session.ts): in memory only (Q96).

/** The prototype's role switch, sent to the stand-in server as a header (the real API reads the token). */
let prototypeRole: Role = "owner";
export function setPrototypeRole(role: Role): void {
  prototypeRole = role;
}

/**
 * What carries the request. The real API by default; the stand-in server only in a build or a test
 * run that asked for it (`VITE_API_MOCK=1`, see mode.ts), loaded on demand so it is never in `web/dist`.
 */
let transportOverride: typeof fetch | null = null;
/** Tests only: put a stand-in `fetch` under `request()`. */
export function setTransportForTests(next: typeof fetch | null): void {
  transportOverride = next;
}
async function transport(input: string, init: RequestInit): Promise<Response> {
  if (transportOverride) return transportOverride(input, init);
  if (__API_MOCK__) return (await import("./mockServer")).mockFetch(input, init);
  return fetch(input, init);
}

export interface RequestOptions {
  method?: "GET" | "POST" | "PATCH" | "PUT" | "DELETE";
  body?: unknown;
  /** A multipart body (the import upload). The browser sets the boundary, so no Content-Type here. */
  form?: FormData;
  ifMatch?: string;
  signal?: AbortSignal;
  /** Extra request headers (the locked screen's key routes ask for the page's own header). */
  headers?: Record<string, string>;
}

function send(path: string, options: RequestOptions): Promise<Response> {
  const headers = new Headers({ Accept: "application/json, application/problem+json" });
  const token = getAccessToken();
  if (token) headers.set("Authorization", `Bearer ${token}`);
  if (__API_MOCK__) headers.set("X-Prototype-Role", prototypeRole);
  if (options.ifMatch) headers.set("If-Match", options.ifMatch);
  for (const [name, value] of Object.entries(options.headers ?? {})) headers.set(name, value);
  if (options.body !== undefined && !options.form) headers.set("Content-Type", "application/json");
  return transport(path, {
    method: options.method ?? "GET",
    headers,
    body: options.form ?? (options.body === undefined ? undefined : JSON.stringify(options.body)),
    signal: options.signal,
    cache: "no-store",
  });
}

const lockedHooks = new Set<() => void>();
/** Runs when an answer says that FinHive is locked, so the page shows it at once (Q243). */
export function onKeyLocked(hook: () => void): () => void {
  lockedHooks.add(hook);
  return () => lockedHooks.delete(hook);
}

/**
 * One request. Never logs or echoes the body: it can hold names and amounts. A 401 (the access token
 * ran out) refreshes the session once and repeats the request once; if the refresh fails the session
 * is over and the sign-in screen shows.
 */
export async function request(path: string, options: RequestOptions = {}): Promise<Response> {
  let response = await send(path, options);
  if (response.status === 401) {
    const refreshed = await refreshOnce();
    if (refreshed === "ok") {
      response = await send(path, options);
      if (response.status === 401) sessionLost();
    } else if (refreshed === "refused") {
      sessionLost(); // the server says the cookie is no good: the session is over
    } else {
      // No answer, a 429 or a 5xx: the cookie may be fine, so keep the session and let the caller say so.
      throw new ApiError({
        type: "about:blank",
        title: "Could not renew the sign-in. Your session is kept. Try again.",
        status: 503,
        code: SESSION_UNAVAILABLE,
      });
    }
  }
  if (!response.ok) {
    const error = new ApiError(await readProblem(response));
    if (error.code === "key_locked") lockedHooks.forEach((hook) => hook());
    throw error;
  }
  return response;
}

/** The ETag of a row: `"v<row_version>"`. A missing If-Match is 428; a stale one is 409 edit_conflict. */
export const etagOf = (rowVersion: number): string => `"v${rowVersion}"`;

export async function requestJson<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const response = await request(path, options);
  return (await response.json()) as T;
}

async function readProblem(response: Response): Promise<Problem & { conflicts?: ApprovalConflicts | null }> {
  try {
    const body = (await response.json()) as Partial<Problem>;
    return {
      type: body.type ?? "about:blank",
      title: body.title ?? response.statusText,
      status: body.status ?? response.status,
      code: body.code ?? "unknown_error",
      detail: body.detail ?? null,
      current_version: body.current_version ?? null,
      errors: body.errors ?? null,
      conflicts: (body as { conflicts?: ApprovalConflicts }).conflicts ?? null,
    };
  } catch {
    return { type: "about:blank", title: response.statusText, status: response.status, code: "unknown_error" };
  }
}
