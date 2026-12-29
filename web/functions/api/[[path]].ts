// The Cloudflare Pages Function that carries /api to the hosted API (lane DEMO-CLOUD; H1 threat model
// T2 and T3). The browser sees one origin, `<project>.pages.dev`; this file forwards /api/* to Cloud
// Run, so there is no CORS and the refresh cookie stays SameSite=Strict.
//
// It is NOT part of the Vite bundle: Pages builds it on its own. It uses no Cloudflare package, only
// the standard Request, Response, Headers and fetch.
//
// Settings (Pages project): `API_ORIGIN` (a variable: the Cloud Run URL) and `FINHIVE_PROXY_KEY` (a
// secret: the same value as the API's FINHIVE_PROXY_KEY).
//
// What it does with the request:
//  - drops every `X-FinHive-*` header the browser sent, except `X-FinHive-Session` (the web app's own
//    cookie-mode switch, which the API needs);
//  - sets `X-FinHive-Client-IP` from `CF-Connecting-IP` and `X-FinHive-Proxy-Key` from the secret, the
//    two headers the API's `ApiPlatformMiddleware` reads (it believes the first only with the second);
//  - drops the browser's `Host`, so the upstream request carries the host of `API_ORIGIN`;
//  - passes method, path, query, the other headers (`If-Match` among them) and the body on.
//  - drops `Forwarded` and `X-Forwarded-*`: the address above is the only one the API may see;
//  - refuses a body above 6 MiB, and stops waiting after 125 s.
// And with the response: status, `ETag` and every `Set-Cookie` (each one, not folded) unchanged. It adds
// the security headers that are missing, and drops the ones that describe the hosting.

export interface ProxyEnv {
  API_ORIGIN?: string;
  FINHIVE_PROXY_KEY?: string;
}

interface ProxyContext {
  request: Request;
  env: ProxyEnv;
}

export const CLIENT_IP_HEADER = "X-FinHive-Client-IP";
export const PROXY_KEY_HEADER = "X-FinHive-Proxy-Key";
/** The one `X-FinHive-*` header a browser may send: the web app asks the API for cookie mode with it. */
const BROWSER_MAY_SEND = new Set(["x-finhive-session"]);
/** Above the API's largest body (5 MiB, `ROUTE_BODY_CAPS`), so the API's own 413 stays the usual one. */
const MAX_BODY_BYTES = 6 * 1024 * 1024;
/** Above the API's own limit (120 s, `FINHIVE_REQUEST_TIMEOUT_SECONDS`), so its 504 comes first. */
const UPSTREAM_TIMEOUT_MS = 125_000;
/** `_headers` does not reach what a Function answers. Set only when the answer has none of its own. */
const DEFAULT_HEADERS = {
  "Cache-Control": "no-store",
  "Referrer-Policy": "no-referrer",
  "Strict-Transport-Security": "max-age=31536000",
  "X-Content-Type-Options": "nosniff",
};
/** Google's front end adds these: they name the host behind the site, or its other ports. */
const NOT_FOR_THE_BROWSER = ["Server", "Alt-Svc", "Via", "X-Cloud-Trace-Context"];

function withDefaults(headers: Headers): Headers {
  for (const [name, value] of Object.entries(DEFAULT_HEADERS)) if (!headers.has(name)) headers.set(name, value);
  // The API sends no HTML: a page here is the hosting's own error page, so nothing in it may run.
  if (headers.get("Content-Type")?.includes("html") && !headers.has("Content-Security-Policy")) {
    headers.set("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'");
  }
  return headers;
}

function problem(status: number, code: string, title: string): Response {
  return new Response(JSON.stringify({ code, title }), {
    status,
    headers: withDefaults(new Headers({ "Content-Type": "application/problem+json" })),
  });
}

/** The API's origin, or null when it is unset or not an http(s) origin. Plain http only for localhost. */
function apiOrigin(raw: string | undefined): URL | null {
  if (!raw) return null;
  let url: URL;
  try {
    url = new URL(raw.trim());
  } catch {
    return null;
  }
  const local = url.hostname === "localhost" || url.hostname === "127.0.0.1";
  if (url.protocol === "https:" || (url.protocol === "http:" && local)) return url;
  return null;
}

export function isApiPath(pathname: string): boolean {
  return pathname === "/api" || pathname.startsWith("/api/");
}

export async function onRequest({ request, env }: ProxyContext): Promise<Response> {
  const incoming = new URL(request.url);
  if (!isApiPath(incoming.pathname)) return problem(404, "not_found", "Not found");

  const origin = apiOrigin(env.API_ORIGIN);
  const key = env.FINHIVE_PROXY_KEY?.trim();
  if (!origin || !key) return problem(503, "proxy_not_configured", "Service not available");

  if (Number(request.headers.get("Content-Length") ?? 0) > MAX_BODY_BYTES) {
    return problem(413, "payload_too_large", "Request too large");
  }

  const headers = new Headers(request.headers);
  for (const name of [...headers.keys()]) {
    const lower = name.toLowerCase();
    const forged = lower.startsWith("x-finhive-") && !BROWSER_MAY_SEND.has(lower);
    if (forged || lower === "forwarded" || lower.startsWith("x-forwarded-")) headers.delete(name);
  }
  // The upstream request names its own host (the one in `API_ORIGIN`): never the browser's.
  headers.delete("host");
  const client = request.headers.get("CF-Connecting-IP")?.trim();
  if (client) headers.set(CLIENT_IP_HEADER, client);
  headers.set(PROXY_KEY_HEADER, key);

  const hasBody = request.method !== "GET" && request.method !== "HEAD";
  const waiting = new AbortController();
  const init: RequestInit & { duplex?: "half" } = {
    method: request.method,
    headers,
    signal: waiting.signal,
    redirect: "manual", // a redirect goes back to the browser as it is
  };
  if (hasBody) {
    init.body = request.body;
    init.duplex = "half";
  }

  let upstream: Response;
  const timer = setTimeout(() => waiting.abort(), UPSTREAM_TIMEOUT_MS); // until the answer starts
  try {
    upstream = await fetch(new Request(new URL(incoming.pathname + incoming.search, origin), init));
  } catch {
    if (waiting.signal.aborted) return problem(504, "upstream_timeout", "Request took too long");
    return problem(502, "bad_gateway", "Service not available"); // no detail: it could name the host
  } finally {
    clearTimeout(timer);
  }
  // `new Headers(...)` keeps each Set-Cookie as its own line.
  const answered = new Headers(upstream.headers);
  for (const name of NOT_FOR_THE_BROWSER) answered.delete(name);
  return new Response(upstream.body, {
    status: upstream.status,
    statusText: upstream.statusText,
    headers: withDefaults(answered),
  });
}
