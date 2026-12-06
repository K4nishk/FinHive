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

// ---- Lane 4b-2: reports made through the API, so a spec never depends on another one (rule 21) ----

import type { APIRequestContext, Page as PageType } from "@playwright/test";
import { expect } from "@playwright/test";

export interface LoanRow {
  reference_id: string;
  borrower_name: string;
  borrower_group: string | null;
  status: string;
  due_date: string | null;
  row_version: number;
}

export async function tokenFor(request: APIRequestContext, role: RoleName): Promise<{ Authorization: string }> {
  const { email, password } = credentialsOf(role);
  const answer = await request.post("/api/auth/token", { data: { email, password } });
  expect(answer.status()).toBe(200);
  return { Authorization: `Bearer ${((await answer.json()) as { access_token: string }).access_token}` };
}

/** Active loans with a due date, in the ledger's order. The first ten are the smokes' (the grid edit), so they are skipped. */
export async function usableLoans(request: APIRequestContext, headers: { Authorization: string }): Promise<LoanRow[]> {
  const list = (await (await request.get("/api/loans?limit=500", { headers })).json()) as { items: LoanRow[] };
  return list.items.filter((l) => l.status !== "Paidoff" && l.due_date).slice(10);
}

/**
 * Makes a pending report of `count` loans taken from `offset` in the usable list, as the bookkeeper.
 * Every spec passes its own offset, so no two reports share a loan (an approval would then be a 409).
 */
export async function createReport(
  request: APIRequestContext,
  offset: number,
  count = 2,
): Promise<{ id: string; refs: string[] }> {
  const headers = await tokenFor(request, "bookkeeper");
  const refs = (await usableLoans(request, headers)).slice(offset, offset + count).map((l) => l.reference_id);
  const made = await request.post("/api/reports", {
    headers,
    data: {
      mode: "Monthly",
      interest_rate: "2",
      commission_rate: "1",
      extension_period: 3,
      extension_period_unit: "months",
      tds_flag: false,
      records: refs.map((reference_id) => ({ reference_id })),
    },
  });
  expect(made.status()).toBe(201);
  return { id: ((await made.json()) as { report_id: string }).report_id, refs };
}

export async function signInAs(page: PageType, role: RoleName): Promise<void> {
  const { email, password } = credentialsOf(role);
  await page.goto("/");
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByTestId("signed-in-role")).toHaveText(`Signed in as ${role}`);
}

/** A sidebar screen. The title is the sidebar button's own; an open tab's buttons have none. */
export const openScreen = (page: PageType, name: "Approvals" | "Reports"): Promise<void> =>
  page.getByTitle(name, { exact: true }).click();

export async function openApproval(page: PageType, id: string): Promise<void> {
  await openScreen(page, "Approvals");
  await page.getByRole("button", { name: new RegExp(id) }).click();
  await expect(page.getByRole("heading", { name: id })).toBeVisible();
}
