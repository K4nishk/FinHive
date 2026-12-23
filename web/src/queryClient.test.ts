// @vitest-environment jsdom
// What the page holds in memory goes when the session ends: the next person sees none of it.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { resetSessionForTests, sessionLost, signIn, signOut, startSession } from "@/auth/session";
import { queryClient } from "./queryClient";

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

beforeEach(async () => {
  vi.stubGlobal("fetch", async (url: string) => {
    if (url === "/api/auth/refresh") return json({ access_token: "tok", expires_in: 3600, token_type: "bearer" });
    if (url === "/api/me") return json({ role: "owner" });
    if (url === "/api/auth/sign-out") return new Response(null, { status: 204 });
    throw new TypeError("unexpected");
  });
  resetSessionForTests();
  await startSession();
  queryClient.setQueryData(["securities"], [{ reference_id: "2026_01_001", borrower_name: "b1" }]);
});
afterEach(() => {
  queryClient.clear();
  vi.unstubAllGlobals();
});

describe("the page's query cache", () => {
  it("is emptied on sign-out", async () => {
    expect(queryClient.getQueryData(["securities"])).toBeDefined();
    await signOut();
    expect(queryClient.getQueryData(["securities"])).toBeUndefined();
  });

  it("is emptied when the session is lost", () => {
    sessionLost();
    expect(queryClient.getQueryData(["securities"])).toBeUndefined();
  });

  it("is emptied when another tab signs out", async () => {
    const other = new BroadcastChannel("finhive-session");
    other.postMessage({ type: "signed-out" });
    await vi.waitFor(() => expect(queryClient.getQueryData(["securities"])).toBeUndefined());
    other.close();
  });

  it("is kept by an ordinary sign-in", async () => {
    await signIn("a@b.example", "pw").catch(() => undefined);
    expect(queryClient.getQueryData(["securities"])).toBeDefined();
  });
});
