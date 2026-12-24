// Lane DEMO-CLOUD, slice 2: the Pages Function that carries /api to the hosted API. `fetch` is faked:
// nothing leaves the machine. The Function lives in web/functions (not in the Vite bundle); the test
// sits in src so vitest and tsc see it.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { CLIENT_IP_HEADER, PROXY_KEY_HEADER, isApiPath, onRequest, type ProxyEnv } from "../../functions/api/[[path]]";

const ENV: ProxyEnv = { API_ORIGIN: "https://finhive-api-abc-el.a.run.app", FINHIVE_PROXY_KEY: "pages-secret" };
const PAGES = "https://finhive.pages.dev";

let seen: Request[] = [];
let answer: () => Response;

beforeEach(() => {
  seen = [];
  answer = () => new Response("{}", { status: 200 });
  vi.stubGlobal("fetch", async (request: Request) => {
    seen.push(request);
    return answer();
  });
});
afterEach(() => vi.unstubAllGlobals());

function call(path: string, init: RequestInit & { duplex?: "half" } = {}, env: ProxyEnv = ENV) {
  return onRequest({ request: new Request(PAGES + path, init), env });
}

describe("what is forwarded", () => {
  it("sends method, path and query to API_ORIGIN, and does not follow a redirect itself", async () => {
    await call("/api/securities?status=Active&limit=5", { headers: { Host: "finhive.pages.dev" } });
    const out = seen[0]!;
    expect(out.method).toBe("GET");
    expect(out.redirect).toBe("manual");
    expect(out.url).toBe("https://finhive-api-abc-el.a.run.app/api/securities?status=Active&limit=5");
  });

  it("does not forward the browser's Host: the upstream request takes the host of API_ORIGIN", async () => {
    await call("/api/me", { headers: { Host: "finhive.pages.dev" } });
    const out = seen[0]!;
    expect(out.headers.get("host")).toBeNull();
    expect(new URL(out.url).host).toBe("finhive-api-abc-el.a.run.app");
  });

  it("drops a forged X-FinHive header and sets the client address and the key itself", async () => {
    await call("/api/me", {
      headers: {
        "CF-Connecting-IP": "203.0.113.7",
        "X-FinHive-Client-IP": "10.9.9.9",
        "X-FinHive-Proxy-Key": "guessed",
        "X-FinHive-Anything-Else": "x",
      },
    });
    const out = seen[0]!;
    expect(out.headers.get(CLIENT_IP_HEADER)).toBe("203.0.113.7");
    expect(out.headers.get(PROXY_KEY_HEADER)).toBe("pages-secret");
    expect(out.headers.get("X-FinHive-Anything-Else")).toBeNull();
    expect([...out.headers.keys()].filter((k) => k === CLIENT_IP_HEADER.toLowerCase())).toHaveLength(1);
  });

  it("sets no client address when Cloudflare gave none, and still never passes a forged one", async () => {
    await call("/api/me", { headers: { "X-FinHive-Client-IP": "10.9.9.9" } });
    expect(seen[0]!.headers.get(CLIENT_IP_HEADER)).toBeNull();
    expect(seen[0]!.headers.get(PROXY_KEY_HEADER)).toBe("pages-secret");
  });

  it("keeps X-FinHive-Session, the web app's cookie-mode switch", async () => {
    await call("/api/auth/refresh", { method: "POST", headers: { "X-FinHive-Session": "cookie" } });
    expect(seen[0]!.headers.get("X-FinHive-Session")).toBe("cookie");
  });

  it("passes If-Match, the cookie, the Origin and the body on", async () => {
    await call("/api/securities/L-1", {
      method: "PATCH",
      headers: {
        "If-Match": '"v3"',
        Cookie: "finhive_refresh=abc",
        Origin: PAGES,
        "Content-Type": "application/json",
      },
      body: JSON.stringify({ amount: 5 }),
      duplex: "half",
    });
    const out = seen[0]!;
    expect(out.method).toBe("PATCH");
    expect(out.headers.get("If-Match")).toBe('"v3"');
    expect(out.headers.get("Cookie")).toBe("finhive_refresh=abc");
    expect(out.headers.get("Origin")).toBe(PAGES);
    expect(await out.text()).toBe('{"amount":5}');
  });
});

describe("what comes back", () => {
  it("returns status, ETag and both Set-Cookie lines unchanged", async () => {
    answer = () => {
      const headers = new Headers({ ETag: '"v4"', "Content-Type": "application/json" });
      headers.append("Set-Cookie", "finhive_refresh=one; HttpOnly; SameSite=Strict; Path=/api/auth");
      headers.append("Set-Cookie", "other=two; HttpOnly; Path=/api");
      return new Response('{"ok":true}', { status: 201, headers });
    };
    const got = await call("/api/auth/token", { method: "POST", body: "{}", duplex: "half" });
    expect(got.status).toBe(201);
    expect(got.headers.get("ETag")).toBe('"v4"');
    expect(got.headers.getSetCookie()).toEqual([
      "finhive_refresh=one; HttpOnly; SameSite=Strict; Path=/api/auth",
      "other=two; HttpOnly; Path=/api",
    ]);
    expect(await got.text()).toBe('{"ok":true}');
  });

  it("passes an error status and a redirect as they are", async () => {
    answer = () => new Response("", { status: 412 });
    expect((await call("/api/securities/L-1", { method: "PATCH", body: "{}", duplex: "half" })).status).toBe(412);
    answer = () => new Response(null, { status: 302, headers: { Location: "/somewhere" } });
    const redirect = await call("/api/x");
    expect(redirect.status).toBe(302);
    expect(redirect.headers.get("Location")).toBe("/somewhere");
  });
});

describe("what it does not do", () => {
  it("does not handle a path outside /api", async () => {
    for (const path of ["/", "/securities", "/apix", "/api-docs", "/assets/app.js"]) {
      expect((await call(path)).status).toBe(404);
    }
    expect(seen).toHaveLength(0);
    expect(isApiPath("/api")).toBe(true);
    expect(isApiPath("/api/me")).toBe(true);
    expect(isApiPath("/apix")).toBe(false);
  });

  it("refuses with 503 when the origin or the key is missing, and sends nothing", async () => {
    expect((await call("/api/me", {}, { FINHIVE_PROXY_KEY: "k" })).status).toBe(503);
    expect((await call("/api/me", {}, { API_ORIGIN: ENV.API_ORIGIN })).status).toBe(503);
    expect((await call("/api/me", {}, { API_ORIGIN: "http://api.example", FINHIVE_PROXY_KEY: "k" })).status).toBe(503);
    expect((await call("/api/me", {}, { API_ORIGIN: "not a url", FINHIVE_PROXY_KEY: "k" })).status).toBe(503);
    expect(seen).toHaveLength(0);
  });

  it("answers 502 with no detail when the API cannot be reached", async () => {
    vi.stubGlobal("fetch", async () => {
      throw new Error("connect ECONNREFUSED finhive-api-abc-el.a.run.app");
    });
    const got = await call("/api/me");
    expect(got.status).toBe(502);
    const body = await got.text();
    expect(body).not.toContain("run.app");
    expect(body).not.toContain("pages-secret");
  });
});

describe("hardening of the answer and the call", () => {
  it("adds the security headers when the answer is not the API's own (a Google error page)", async () => {
    answer = () =>
      new Response("<html>Service Unavailable</html>", {
        status: 503,
        headers: {
          "Content-Type": "text/html",
          Server: "Google Frontend",
          "Alt-Svc": 'h3=":443"',
          "X-Cloud-Trace-Context": "abc",
        },
      });
    const got = await call("/api/me");
    expect(got.status).toBe(503);
    expect(got.headers.get("X-Content-Type-Options")).toBe("nosniff");
    expect(got.headers.get("Cache-Control")).toBe("no-store");
    expect(got.headers.get("Strict-Transport-Security")).toMatch(/^max-age=31536000/);
    expect(got.headers.get("Content-Security-Policy")).toBe("default-src 'none'; frame-ancestors 'none'");
    for (const name of ["Server", "Alt-Svc", "X-Cloud-Trace-Context"]) expect(got.headers.get(name)).toBeNull();
  });

  it("puts the same headers on its own refusals", async () => {
    const got = await call("/api/me", {}, {});
    expect(got.headers.get("X-Content-Type-Options")).toBe("nosniff");
    expect(got.headers.get("Strict-Transport-Security")).toMatch(/^max-age=31536000/);
  });

  it("refuses a body larger than any route takes, and sends nothing", async () => {
    const big = { method: "POST", headers: { "Content-Length": String(6 * 1024 * 1024 + 1) }, body: "x" };
    const got = await call("/api/imports", { ...big, duplex: "half" });
    expect(got.status).toBe(413);
    expect(((await got.json()) as { code: string }).code).toBe("payload_too_large");
    expect(seen).toHaveLength(0);
  });

  it("does not pass the browser's forwarding headers on", async () => {
    await call("/api/me", {
      headers: { "X-Forwarded-For": "1.2.3.4", "X-Forwarded-Host": "evil.example", Forwarded: "for=1.2.3.4" },
    });
    for (const name of ["X-Forwarded-For", "X-Forwarded-Host", "Forwarded"])
      expect(seen[0]!.headers.get(name)).toBeNull();
  });

  it("stops waiting for a server that never answers, with 504", async () => {
    vi.useFakeTimers();
    try {
      vi.stubGlobal(
        "fetch",
        (request: Request) =>
          new Promise((_, reject) => request.signal.addEventListener("abort", () => reject(new Error("aborted")))),
      );
      const pending = call("/api/me");
      await vi.advanceTimersByTimeAsync(130_000);
      const got = await pending;
      expect(got.status).toBe(504);
      expect(((await got.json()) as { code: string }).code).toBe("upstream_timeout");
    } finally {
      vi.useRealTimers();
    }
  }, 3_000);

  it("cannot be pointed at another host through the path", async () => {
    for (const path of [
      "/api//evil.example/x",
      "/api/..%2f..%2fevil",
      "/api/@evil.example",
      "/api/%5c%5cevil.example",
    ]) {
      await call(path);
      expect(new URL(seen.at(-1)!.url).host).toBe("finhive-api-abc-el.a.run.app");
    }
  });
});
