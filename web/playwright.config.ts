import { tmpdir } from "node:os";
import { join } from "node:path";
import { defineConfig, devices } from "@playwright/test";

// The smokes run against the real desktop API on its own port, with the built app (`npm run build`
// first). Browsers come from PLAYWRIGHT_BROWSERS_PATH. CI runs the Chromium project; WebKit is for
// the cookie experiment (`npm run e2e -- --project=webkit e2e/cookie-secure.spec.ts`).
const PORT = Number(process.env.FINHIVE_E2E_PORT ?? 8791);
export const CREDENTIALS = process.env.FINHIVE_E2E_CREDENTIALS ?? join(tmpdir(), "finhive-e2e-credentials.json");
process.env.FINHIVE_E2E_CREDENTIALS = CREDENTIALS;

export default defineConfig({
  testDir: "e2e",
  fullyParallel: false,
  workers: 1, // one ledger and one 120-requests-a-minute bucket: the roles take turns
  retries: 0,
  reporter: [["list"]],
  timeout: 60_000,
  use: { baseURL: `http://127.0.0.1:${PORT}`, trace: "off" },
  projects: [
    { name: "chromium", use: { ...devices["Desktop Chrome"] } },
    { name: "webkit", use: { ...devices["Desktop Safari"] } },
  ],
  webServer: {
    command: `${process.env.FINHIVE_E2E_PYTHON ?? "python"} e2e/serve.py --port ${PORT} --credentials "${CREDENTIALS}"`,
    url: `http://127.0.0.1:${PORT}/api/admin/health`,
    reuseExistingServer: false,
    timeout: 120_000,
    stdout: "pipe",
    stderr: "pipe",
  },
});
