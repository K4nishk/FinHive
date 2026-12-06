/**
 * True only for a build or a test run that asks for the stand-in server (`VITE_API_MOCK=1`, and
 * vitest). Every other build, `web/dist` included, talks to the real API (Q94).
 *
 * Code that must be GONE from `web/dist` (the stand-in server, the demo panel, the presenter notes,
 * the role switch) is guarded with `__API_MOCK__` itself, which the bundler replaces with a literal
 * in every module, so the guarded branch and what only it imports are dropped. Importing this
 * constant is fine where nothing has to disappear. `npm run check:dist` fails the build if any of
 * it is still in `dist`.
 */
export const API_MOCK: boolean = __API_MOCK__;
