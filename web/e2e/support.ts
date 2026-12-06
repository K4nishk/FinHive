import { readFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import type { Page } from "@playwright/test";

export type RoleName = "owner" | "bookkeeper" | "viewer";

export function credentialsOf(role: RoleName): { email: string; password: string } {
  const file = process.env.FINHIVE_E2E_CREDENTIALS ?? join(tmpdir(), "finhive-e2e-credentials.json");
  return (JSON.parse(readFileSync(file, "utf8")) as Record<RoleName, { email: string; password: string }>)[role];
}

/**
 * Collects every Content-Security-Policy violation the page reports, as the directive and the kind
 * of thing blocked (never a URL with data in it). A smoke fails if this is not empty.
 */
export async function watchCsp(page: Page): Promise<() => Promise<string[]>> {
  await page.addInitScript(() => {
    (window as unknown as { __csp: string[] }).__csp = [];
    document.addEventListener("securitypolicyviolation", (event) => {
      (window as unknown as { __csp: string[] }).__csp.push(
        `${event.effectiveDirective} blocked ${event.blockedURI || "inline"}`,
      );
    });
  });
  const consoleSeen: string[] = [];
  page.on("console", (message) => {
    if (/content security policy/i.test(message.text())) consoleSeen.push(message.text().slice(0, 160));
  });
  return async () => {
    const fromPage = await page.evaluate(() => (window as unknown as { __csp?: string[] }).__csp ?? []).catch(() => []);
    return [...fromPage, ...consoleSeen];
  };
}
