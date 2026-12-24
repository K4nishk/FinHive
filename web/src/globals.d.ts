// Set by `define` in vite.config.ts: true only for a build or test run that asked for the stand-in
// server (`VITE_API_MOCK=1`, or vitest). The bundler replaces it with a literal, so what sits behind a
// `false` is not in `web/dist` (see api/mode.ts).
declare const __API_MOCK__: boolean;

// True only for `npm run build:demo-file`: the one-file guided demo a client may see. It is the
// stand-in build without what is for developers, or not in the real app (Preferences, Admin).
declare const __DEMO_FILE__: boolean;
