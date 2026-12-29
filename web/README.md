# FinHive web app

## What it is

The web app is a React single-page app (Vite, TanStack Query, AG Grid). The desktop app serves it
at `http://127.0.0.1:8765/` and it talks to the desktop's own API on the same address. It signs in
with `POST /api/auth/token`. The access token stays in the page's memory. The refresh token stays
in an HttpOnly cookie that the page cannot read.

Wave 4b, lane 4b-1 built the shell and sign-in, and the Securities, Import and Export screens. The
Approvals, Reports, Ask, Preferences and Admin screens stay hidden until their lanes finish.

## In plain words

The desktop app is a shop. The web app is a window onto the shop that opens from a browser. You
sign in once at the door. The door gives you a day pass (the access token) that you hold in your
hand. It also puts a locked card (the cookie) in your pocket. When the pass runs out, the
browser shows the card and gets a new pass. You never see the card, and a thief on another web
page cannot use it.

## Run it

Use these commands in the `web` folder.

| Goal                           | Command                                                                         |
| ------------------------------ | ------------------------------------------------------------------------------- |
| Install                        | `npm ci`                                                                        |
| Build the app for the desktop  | `npm run build`                                                                 |
| Open it                        | Start the desktop app, then open `http://127.0.0.1:8765/`                       |
| Work on it with hot reload     | `npm run dev` (needs the desktop running; it proxies `/api` to port 8765)       |
| Run the demo with made-up data | `VITE_API_MOCK=1 npm run dev`                                                   |
| Regenerate the API types       | Copy `tests/api/openapi.json` to `src/api/openapi.json`, then `npm run gen:api` |

`npm run dev` rewrites the `Origin` header of every proxied request to the desktop's own address, so the API's cross-site check (`Origin` must match the server) does not run in that mode. Test the real check against the desktop's own page, not the dev server.

The desktop looks for `web/dist` at the repository root. Set `FINHIVE_WEB_DIST` to use another
folder.

## Check it

| Check                                  | Command                                                                          |
| -------------------------------------- | -------------------------------------------------------------------------------- |
| Types                                  | `npm run typecheck`                                                              |
| Unit and component tests               | `npm test`                                                                       |
| Lint and format                        | `npm run lint` and `npm run format:check`                                        |
| No demo code in the build              | `npm run check:dist` (run it after `npm run build`)                              |
| Smokes in a real browser, one per role | `npm run e2e` (needs Playwright browsers and the Python app; see `e2e/serve.py`) |

## Mock data and the real API

Vitest and `VITE_API_MOCK=1` use a stand-in server inside the page (`src/api/mockServer.ts`). The
demo panel, the presenter notes, the role switch and "Try a blocked write" exist only in that
build. A production build removes them, and `npm run check:dist` fails if any of them stays.

## Not here yet

Approvals, Reports, Ask FinHive, Preferences and Admin. Each is behind `const MOCK` in
`src/App.tsx`. The lane that makes a screen real removes its guard.
