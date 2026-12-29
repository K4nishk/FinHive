// @vitest-environment jsdom
// The session (Q96): the access token stays in memory, the refresh token is the API's cookie, a reload
// signs in again through it, and what a failure says never repeats what was typed.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { request, SESSION_UNAVAILABLE, setTransportForTests } from "@/api/client";
import {
  getAccessToken,
  getSessionState,
  onSignedOut,
  refreshOnce,
  resetSessionForTests,
  retrySession,
  sessionLost,
  signIn,
  signOut,
  startSession,
  TRY_AGAIN,
} from "./session";

type Call = { url: string; init: RequestInit };
const calls: Call[] = [];
let answers: Map<string, () => Response | Promise<Response>>;

const json = (body: unknown, status = 200, headers: Record<string, string> = {}) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json", ...headers } });

beforeEach(() => {
  calls.length = 0;
  answers = new Map();
  vi.stubGlobal("fetch", async (url: string, init: RequestInit = {}) => {
    calls.push({ url, init });
    const answer = answers.get(`${init.method ?? "GET"} ${url}`);
    if (!answer) throw new TypeError("network down");
    return answer();
  });
  resetSessionForTests();
});
afterEach(() => vi.unstubAllGlobals());

const header = (call: Call | undefined, name: string) => new Headers(call?.init.headers).get(name);
const answerSignedIn = (role = "owner") => {
  answers.set("POST /api/auth/refresh", () => json({ access_token: "tok-1", expires_in: 3600, token_type: "bearer" }));
  answers.set("GET /api/me", () => json({ role, user_id: "u", org_id: "o", org_name: "n", features: [] }));
};

describe("a page load", () => {
  it("signs in again through the cookie: one refresh with the cookie header and no body, then the role", async () => {
    answerSignedIn("bookkeeper");
    await startSession();

    expect(calls.map((c) => `${c.init.method ?? "GET"} ${c.url}`)).toEqual(["POST /api/auth/refresh", "GET /api/me"]);
    expect(header(calls[0], "X-FinHive-Session")).toBe("cookie");
    expect(calls[0]?.init.body).toBeUndefined();
    expect(header(calls[0], "Authorization")).toBeNull();
    expect(header(calls[1], "Authorization")).toBe("Bearer tok-1");
    expect(getSessionState()).toEqual({ status: "signedIn", role: "bookkeeper", notice: null });
    expect(getAccessToken()).toBe("tok-1");
  });

  it("lands on the sign-in screen, asking nothing more, when there is no cookie", async () => {
    answers.set("POST /api/auth/refresh", () => json({ code: "invalid_token" }, 401));
    await startSession();

    expect(calls).toHaveLength(1);
    expect(getSessionState()).toEqual({ status: "signedOut", role: null, notice: null });
    expect(getAccessToken()).toBeNull();
  });

  it("keeps the token in memory only: nothing in localStorage or sessionStorage", async () => {
    answerSignedIn();
    await startSession();

    for (const store of [localStorage, sessionStorage]) {
      expect(store.length).toBe(0);
    }
    expect(document.cookie).not.toContain("tok-1");
  });

  it("is one silent sign-in however often it is asked for", async () => {
    answerSignedIn();
    await Promise.all([startSession(), startSession()]);
    expect(calls.filter((c) => c.url === "/api/auth/refresh")).toHaveLength(1);
  });
});

describe("refreshing", () => {
  it("is one call at a time, so the cookie is rotated once", async () => {
    answerSignedIn();
    const [a, b, c] = await Promise.all([refreshOnce(), refreshOnce(), refreshOnce()]);
    expect([a, b, c]).toEqual(["ok", "ok", "ok"]);
    expect(calls).toHaveLength(1);
  });

  it("forgets the token when the API refuses", async () => {
    answerSignedIn();
    await refreshOnce();
    answers.set("POST /api/auth/refresh", () => json({ code: "invalid_token" }, 401));
    expect(await refreshOnce()).toBe("refused");
    expect(getAccessToken()).toBeNull();
  });
});

describe("signing in", () => {
  const typed = { email: "owner@finhive.local", password: "correct horse battery" };

  it("posts the email and password in cookie mode and signs in with the role GET /api/me names", async () => {
    answers.set("POST /api/auth/token", () => json({ access_token: "tok-2", expires_in: 3600, token_type: "bearer" }));
    answers.set("GET /api/me", () => json({ role: "viewer" }));

    expect(await signIn(typed.email, typed.password)).toEqual({ ok: true });

    expect(header(calls[0], "X-FinHive-Session")).toBe("cookie");
    expect(JSON.parse(String(calls[0]?.init.body))).toEqual(typed);
    expect(getSessionState()).toEqual({ status: "signedIn", role: "viewer", notice: null });
    expect(JSON.stringify(getSessionState())).not.toContain(typed.password);
  });

  it("says one thing for a wrong email or password, and never repeats what was typed", async () => {
    answers.set("POST /api/auth/token", () =>
      json({ code: "invalid_credentials", title: "Email or password is wrong" }, 401),
    );
    const result = await signIn(typed.email, typed.password);
    expect(result).toEqual({ ok: false, message: "Email or password is wrong." });
    expect(JSON.stringify(result)).not.toContain(typed.password);
    expect(getAccessToken()).toBeNull();
  });

  it("tells a locked-out person how long to wait", async () => {
    answers.set("POST /api/auth/token", () => json({ code: "rate_limited" }, 429, { "Retry-After": "120" }));
    const result = await signIn(typed.email, typed.password);
    expect(result).toEqual({ ok: false, message: "Too many sign-in attempts. Try again in 120 seconds." });
  });

  it("says the sign-in service did not answer, not that the password is wrong", async () => {
    answers.set("POST /api/auth/token", () => json({ code: "signin_unavailable" }, 503));
    const result = await signIn(typed.email, typed.password);
    expect(result).toEqual({
      ok: false,
      message: "The sign-in service did not answer. Wait a minute, then try again.",
    });
    expect(getAccessToken()).toBeNull();
  });

  it("says so when the API cannot be reached", async () => {
    const result = await signIn(typed.email, typed.password);
    expect(result).toEqual({ ok: false, message: "Cannot reach FinHive. Is it still running?" });
  });

  it("signs a person with no access out again at once", async () => {
    answers.set("POST /api/auth/token", () => json({ access_token: "tok-3", expires_in: 3600, token_type: "bearer" }));
    answers.set("GET /api/me", () => json({ code: "no_membership" }, 403));
    answers.set("POST /api/auth/sign-out", () => new Response(null, { status: 204 }));
    const result = await signIn(typed.email, typed.password);
    expect(result.ok).toBe(false);
    expect(getAccessToken()).toBeNull();
    expect(calls.at(-1)?.url).toBe("/api/auth/sign-out");
  });
});

describe("signing out", () => {
  it("revokes the cookie's token, forgets the access token and tells the page to empty its cache", async () => {
    answerSignedIn();
    await startSession();
    answers.set("POST /api/auth/sign-out", () => new Response(null, { status: 204 }));
    const emptied = vi.fn();
    const off = onSignedOut(emptied);

    await signOut();

    off();
    const call = calls.at(-1);
    expect(`${call?.init.method ?? "GET"} ${call?.url}`).toBe("POST /api/auth/sign-out");
    expect(header(call, "X-FinHive-Session")).toBe("cookie");
    expect(getAccessToken()).toBeNull();
    expect(getSessionState().status).toBe("signedOut");
    expect(emptied).toHaveBeenCalledTimes(1);
  });

  it("still forgets everything when the API cannot be reached", async () => {
    answerSignedIn();
    await startSession();
    await signOut();
    expect(getAccessToken()).toBeNull();
    expect(getSessionState().status).toBe("signedOut");
  });

  it("a lost session says why on the sign-in screen", async () => {
    answerSignedIn();
    await startSession();
    sessionLost();
    expect(getSessionState()).toEqual({
      status: "signedOut",
      role: null,
      notice: "Your session ended. Sign in again.",
    });
  });
});

describe("a server that cannot be asked", () => {
  it("keeps the cookie and offers another try when the page load cannot reach the server", async () => {
    await startSession(); // no answer set: the fetch throws

    expect(getSessionState()).toMatchObject({ status: "unavailable", notice: TRY_AGAIN });
    expect(calls.map((c) => c.url)).toEqual(["/api/auth/refresh"]); // nothing signed out
  });

  it.each([429, 500, 503])("keeps the session when the page load's refresh answers %i", async (status) => {
    answers.set("POST /api/auth/refresh", () => json({ code: "x" }, status));
    await startSession();

    expect(getSessionState().status).toBe("unavailable");
    expect(calls.some((c) => c.url === "/api/auth/sign-out")).toBe(false);
  });

  it("keeps the session when /api/me fails after a good refresh, and signs out only on a 403", async () => {
    answers.set("POST /api/auth/refresh", () =>
      json({ access_token: "tok-1", expires_in: 3600, token_type: "bearer" }),
    );
    answers.set("GET /api/me", () => json({ code: "boom" }, 503));
    await startSession();

    expect(getSessionState()).toMatchObject({ status: "unavailable", notice: TRY_AGAIN });
    expect(calls.some((c) => c.url === "/api/auth/sign-out")).toBe(false);

    answers.set("GET /api/me", () => json({ code: "no_membership" }, 403));
    answers.set("POST /api/auth/sign-out", () => new Response(null, { status: 204 }));
    await retrySession();

    expect(getSessionState()).toMatchObject({ status: "signedOut", notice: "This account cannot use FinHive." });
    expect(calls.at(-1)?.url).toBe("/api/auth/sign-out");
  });

  it("signs in once the server answers again", async () => {
    await startSession();
    answerSignedIn("bookkeeper");
    await retrySession();

    expect(getSessionState()).toMatchObject({ status: "signedIn", role: "bookkeeper" });
  });

  it("does not revoke the cookie when sign-in cannot read the role", async () => {
    answers.set("POST /api/auth/token", () => json({ access_token: "tok-3", expires_in: 3600, token_type: "bearer" }));
    answers.set("GET /api/me", () => json({ code: "boom" }, 500));
    const result = await signIn("a@b.example", "pw");

    expect(result.ok).toBe(false);
    expect(getAccessToken()).toBeNull();
    expect(calls.some((c) => c.url === "/api/auth/sign-out")).toBe(false);
  });
});

describe("an outage while a screen is open (rule 12)", () => {
  afterEach(() => setTransportForTests(null));

  it.each([
    ["a 503", () => json({ code: "signin_unavailable" }, 503)],
    ["no connection", () => Promise.reject(new TypeError("network down"))],
  ])("%s on refresh fails that request only, and the next one tries again", async (_name, refresh) => {
    answerSignedIn();
    await startSession();
    setTransportForTests(async () =>
      getAccessToken() === "tok-2" ? json({ ok: true }) : json({ code: "token_expired" }, 401),
    );
    answers.set("POST /api/auth/refresh", refresh);
    const emptied = vi.fn();
    const off = onSignedOut(emptied);

    await expect(request("/api/reports")).rejects.toMatchObject({ code: SESSION_UNAVAILABLE, status: 503 });
    expect(getSessionState().status).toBe("signedIn");
    expect(emptied).not.toHaveBeenCalled();
    expect(calls.some((c) => c.url === "/api/auth/sign-out")).toBe(false);

    answers.set("POST /api/auth/refresh", () => json({ access_token: "tok-2" }));
    expect((await request("/api/reports")).status).toBe(200);
    off();
  });
});

describe("the other tabs", () => {
  let other: BroadcastChannel;
  beforeEach(() => {
    other = new BroadcastChannel("finhive-session");
  });
  afterEach(() => other.close());

  const heard = () =>
    new Promise<unknown>((resolve) => {
      other.onmessage = (event) => resolve(event.data);
    });

  it("signing out here tells the other tabs", async () => {
    answerSignedIn();
    await startSession();
    answers.set("POST /api/auth/sign-out", () => new Response(null, { status: 204 }));
    const message = heard();

    await signOut();

    expect(await message).toEqual({ type: "signed-out" });
  });

  it("a sign-out in another tab ends this session, forgets the token and empties the cache", async () => {
    answerSignedIn();
    await startSession();
    const emptied = vi.fn();
    const off = onSignedOut(emptied);

    other.postMessage({ type: "signed-out" });
    await vi.waitFor(() => expect(getSessionState().status).toBe("signedOut"));

    off();
    expect(getAccessToken()).toBeNull();
    expect(emptied).toHaveBeenCalledTimes(1);
    expect(getSessionState().notice).toBe("You signed out in another tab.");
    expect(calls.some((c) => c.url === "/api/auth/sign-out")).toBe(false); // the other tab did that
  });

  it("a sign-in in another tab makes this one read its role again", async () => {
    answerSignedIn("owner");
    await startSession();
    expect(getSessionState().role).toBe("owner");
    answerSignedIn("viewer"); // the shared cookie now belongs to someone else

    other.postMessage({ type: "signed-in" });
    await vi.waitFor(() => expect(getSessionState().role).toBe("viewer"));

    expect(getSessionState().status).toBe("signedIn");
  });

  it("signing in here tells the other tabs", async () => {
    await startSession(); // refused: signed out
    answers.set("POST /api/auth/refresh", () => json({ code: "invalid_token" }, 401));
    answers.set("POST /api/auth/token", () => json({ access_token: "tok-3", expires_in: 3600, token_type: "bearer" }));
    answers.set("GET /api/me", () => json({ role: "owner" }));
    const message = heard();

    await signIn("a@b.example", "pw");

    expect(await message).toEqual({ type: "signed-in" });
  });

  it("ignores a message it does not know", async () => {
    answerSignedIn();
    await startSession();

    other.postMessage({ type: "something-else" });
    other.postMessage("signed-out");
    await new Promise((resolve) => setTimeout(resolve, 50));

    expect(getSessionState().status).toBe("signedIn");
  });
});
