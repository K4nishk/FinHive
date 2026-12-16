import { defineConfig, devices } from "@playwright/test";
import { credentialsFileOf, portOf, type ProjectName } from "./e2e/servers";

// The smokes run against the real desktop API on its own port, with the built app (`npm run build`
// first). Browsers come from PLAYWRIGHT_BROWSERS_PATH. CI runs the Chromium project; WebKit is for
// the cookie experiment (`npm run e2e -- --project=webkit e2e/cookie-secure.spec.ts`).
// Each project has its own server (e2e/servers.ts): Chromium on FINHIVE_E2E_PORT (8791), WebKit on
// the next port. Playwright starts both whichever project runs.
const DEVICES: Record<ProjectName, (typeof devices)[string]> = {
  chromium: devices["Desktop Chrome"]!,
  webkit: devices["Desktop Safari"]!,
};
const python = process.env.FINHIVE_E2E_PYTHON ?? "python";

export default defineConfig({
  testDir: "e2e",
  fullyParallel: false,
  workers: 1, // one ledger per project: the roles take turns
  retries: 0,
  reporter: [["list"]],
  timeout: 60_000,
  use: { trace: "off" },
  projects: (Object.keys(DEVICES) as ProjectName[]).map((name) => ({
    name,
    use: { ...DEVICES[name], baseURL: `http://127.0.0.1:${portOf(name)}` },
  })),
  webServer: (Object.keys(DEVICES) as ProjectName[]).map((name) => ({
    command: `${python} e2e/serve.py --port ${portOf(name)} --credentials "${credentialsFileOf(portOf(name))}"`,
    url: `http://127.0.0.1:${portOf(name)}/api/admin/health`,
    reuseExistingServer: false,
    timeout: 120_000,
    stdout: "pipe" as const,
    stderr: "pipe" as const,
  })),
});
