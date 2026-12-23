// @vitest-environment jsdom
// request(): the bearer token goes along; an expired access token refreshes once and the request is
// repeated once; a session that cannot be refreshed ends (Q96).
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { getAccessToken, getSessionState, resetSessionForTests, startSession } from "@/auth/session";
import { ApiError, request, SESSION_UNAVAILABLE, setTransportForTests } from "./client";

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

let sent: { url: string; authorization: string | null }[];
let refreshes: number;
let refreshAnswer: () => Response;
let serverAccepts: string;

beforeEach(async () => {
  sent = [];
  refreshes = 0;
  serverAccepts = "tok-new";
  let n = 0;
  refreshAnswer = () =>
    json({ access_token: n++ === 0 ? "tok-old" : "tok-new", expires_in: 3600, token_type: "bearer" });
  vi.stubGlobal("fetch", async (url: string) => {
    if (url === "/api/auth/refresh") {
      refreshes += 1;
      return refreshAnswer();
    }
    if (url === "/api/me") return json({ role: "owner" });
    throw new TypeError("unexpected");
  });
  setTransportForTests(async (url, init) => {
    const authorization = new Headers(init?.headers).get("Authorization");
    sent.push({ url: String(url), authorization });
    if (authorization !== `Bearer ${serverAccepts}`)
      return json({ code: "token_expired", title: "Session expired", status: 401 }, 401);
    return json({ ok: true });
  });
  resetSessionForTests();
  await startSession(); // signed in with "tok-old", which the server no longer accepts
});
afterEach(() => {
  setTransportForTests(null);
  vi.unstubAllGlobals();
});

describe("request after the access token ran out", () => {
  it("refreshes once, repeats the request once with the new token, and answers", async () => {
    const response = await request("/api/securities");

    expect(await response.json()).toEqual({ ok: true });
    expect(sent.map((s) => s.authorization)).toEqual(["Bearer tok-old", "Bearer tok-new"]);
    expect(refreshes).toBe(2); // one at page load, one for the expired token
  });

  it("shares one refresh between requests that fail together", async () => {
    await Promise.all([request("/api/securities"), request("/api/lookups/groups"), request("/api/securities/export")]);
    expect(refreshes).toBe(2);
    expect(sent.filter((s) => s.authorization === "Bearer tok-new")).toHaveLength(3);
  });

  it("does not repeat a second time when the new token is refused too: the session is over", async () => {
    serverAccepts = "nothing";
    const failed = await request("/api/securities").catch((e: unknown) => e);

    expect(failed).toBeInstanceOf(ApiError);
    expect((failed as ApiError).status).toBe(401);
    expect(sent).toHaveLength(2); // the first try and the one repeat
    expect(getSessionState()).toMatchObject({ status: "signedOut", notice: "Your session ended. Sign in again." });
    expect(getAccessToken()).toBeNull();
  });

  it("ends the session without repeating when the server says the cookie is no good (401)", async () => {
    refreshAnswer = () => json({ code: "invalid_token" }, 401);
    const failed = await request("/api/securities").catch((e: unknown) => e);

    expect((failed as ApiError).status).toBe(401);
    expect(sent).toHaveLength(1);
    expect(getSessionState().status).toBe("signedOut");
  });

  it.each([
    ["a 429 (the shared body limit)", () => json({ code: "rate_limited" }, 429)],
    ["a 503", () => json({ code: "unavailable" }, 503)],
    ["a 500", () => json({ code: "boom" }, 500)],
  ])("keeps the session and says to try again when the refresh answers %s", async (_name, answer) => {
    refreshAnswer = answer;
    const failed = await request("/api/securities").catch((e: unknown) => e);

    expect(failed).toBeInstanceOf(ApiError);
    expect((failed as ApiError).code).toBe(SESSION_UNAVAILABLE);
    expect((failed as ApiError).message).toContain("Try again");
    expect(sent).toHaveLength(1); // no repeat with a token that was not renewed
    expect(getSessionState().status).toBe("signedIn");
  });

  it("keeps the session when the refresh cannot reach the server at all", async () => {
    refreshAnswer = () => {
      throw new TypeError("network down");
    };
    const failed = await request("/api/securities").catch((e: unknown) => e);

    expect((failed as ApiError).code).toBe(SESSION_UNAVAILABLE);
    expect(getSessionState().status).toBe("signedIn");
  });
});

describe("request otherwise", () => {
  it("sends the bearer token and never refreshes for another refusal", async () => {
    serverAccepts = "tok-old";
    setTransportForTests(async (url, init) => {
      sent.push({ url: String(url), authorization: new Headers(init?.headers).get("Authorization") });
      return json({ code: "forbidden", title: "Your role cannot do this", status: 403 }, 403);
    });
    const failed = await request("/api/securities", { method: "POST", body: {} }).catch((e: unknown) => e);

    expect((failed as ApiError).code).toBe("forbidden");
    expect(sent).toEqual([{ url: "/api/securities", authorization: "Bearer tok-old" }]);
    expect(refreshes).toBe(1); // the page load's
    expect(getSessionState().status).toBe("signedIn");
  });
});
