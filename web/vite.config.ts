import { fileURLToPath, URL } from "node:url";
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

// The desktop serves the built app at http://127.0.0.1:8765/ (Q95), so `dist` is built for the root of
// that one origin. `npm run dev` runs on the real API by default: start the desktop first, and Vite
// forwards /api to it. The stand-in server needs `VITE_API_MOCK=1` (the unit tests set it themselves).
const API = "http://127.0.0.1:8765";
// The stand-in server only when asked (`VITE_API_MOCK=1`) and under vitest (its tests run on it).
const mock = process.env.VITE_API_MOCK === "1" || process.env.VITEST === "true";

export default defineConfig({
  base: "/",
  define: {
    __API_MOCK__: JSON.stringify(mock),
    __DEMO_FILE__: JSON.stringify(process.env.VITE_DEMO_FILE === "1"),
  },
  plugins: [react(), tailwindcss()],
  resolve: { alias: { "@": fileURLToPath(new URL("./src", import.meta.url)) } },
  server: {
    host: "127.0.0.1",
    proxy: {
      "/api": {
        target: API,
        // The API answers only its own Host (127.0.0.1:8765), and its cookie mode refuses a request
        // whose Origin is not its own: both are rewritten for the dev server's page (port 5173).
        changeOrigin: true,
        configure: (proxy) => {
          proxy.on("proxyReq", (proxyReq) => {
            if (proxyReq.getHeader("origin")) proxyReq.setHeader("origin", API);
          });
        },
      },
    },
  },
  test: {
    environment: "node",
    include: ["src/**/*.test.{ts,tsx}"],
    // Playwright's specs live in e2e/ and run with `npm run e2e`, never here.
    exclude: ["node_modules/**", "e2e/**"],
  },
});
