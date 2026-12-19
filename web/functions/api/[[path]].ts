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
// And with the response: status, `ETag` and every `Set-Cookie` (each one, not folded) unchanged.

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

function problem(status: number, code: string, title: string): Response {
  return new Response(JSON.stringify({ code, title }), {
    status,
    headers: { "Content-Type": "application/problem+json", "Cache-Control": "no-store" },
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

  const headers = new Headers(request.headers);
  for (const name of [...headers.keys()]) {
    if (name.toLowerCase().startsWith("x-finhive-") && !BROWSER_MAY_SEND.has(name.toLowerCase())) {
      headers.delete(name);
    }
  }
  // The upstream request names its own host (the one in `API_ORIGIN`): never the browser's.
  headers.delete("host");
  const client = request.headers.get("CF-Connecting-IP")?.trim();
  if (client) headers.set(CLIENT_IP_HEADER, client);
  headers.set(PROXY_KEY_HEADER, key);

  const hasBody = request.method !== "GET" && request.method !== "HEAD";
  const init: RequestInit & { duplex?: "half" } = {
    method: request.method,
    headers,
    redirect: "manual", // a redirect goes back to the browser as it is
  };
  if (hasBody) {
    init.body = request.body;
    init.duplex = "half";
  }

  let upstream: Response;
  try {
    upstream = await fetch(new Request(new URL(incoming.pathname + incoming.search, origin), init));
  } catch {
    return problem(502, "bad_gateway", "Service not available"); // no detail: it could name the host
  }
  // The same status, body and headers; `new Headers(...)` keeps each Set-Cookie as its own line.
  return new Response(upstream.body, {
    status: upstream.status,
    statusText: upstream.statusText,
    headers: new Headers(upstream.headers),
  });
}
