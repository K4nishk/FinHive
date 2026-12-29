import { readFileSync } from "node:fs";
import { inflateSync } from "node:zlib";
import { test, type Page } from "@playwright/test";
import { credentialsFileOf } from "./servers";

export type RoleName = "owner" | "bookkeeper" | "viewer";

/** The role's account on the running test's own server (each project has one: servers.ts). */
export function credentialsOf(role: RoleName): { email: string; password: string } {
  const port = Number(new URL(String(test.info().project.use.baseURL)).port);
  const file = credentialsFileOf(port);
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

export async function tokenFor(request: APIRequestContext, role: RoleName): Promise<{ Authorization: string }> {
  const { email, password } = credentialsOf(role);
  const answer = await request.post("/api/auth/token", { data: { email, password } });
  expect(answer.status()).toBe(200);
  return { Authorization: `Bearer ${((await answer.json()) as { access_token: string }).access_token}` };
}

/**
 * Securities of the demo ledger (`infrastructure/seed/demo_fixture.py`), by reference id. Each spec has
 * its own pair, so no two reports share a security (an approval would then be a 409) and no spec depends
 * on another (lane rule 21). The first row of the grid is the smokes'; none of these pairs touches it.
 */
export const SECURITIES = {
  approve: { group: "bg7", refs: ["2026_03_001", "2026_03_002"] }, // the UI makes this report
  viewer: { refs: ["2026_01_002", "2026_02_003"] },
  print: { refs: ["2026_02_005", "2026_02_006"] },
  pdf: { refs: ["2026_03_003", "2026_03_004"] },
  rate: { refs: ["2026_02_001", "2026_02_002"] }, // lane RPT: a row's Annual Interest Rate in Modify (borrowers b3, b4)
  sections: { refs: ["2026_02_007", "2026_02_008", "2026_02_004"] }, // lane RPT: three borrowers (b9, b10, b6) in one report
} as const;

/** The report as `GET /api/approvals/{id}` gives it (the owner's token). */
export async function detailOf(
  request: APIRequestContext,
  id: string,
): Promise<{
  records: {
    reference_id: string;
    amount: number;
    borrower_name: string;
    interest_rate: string;
    commission_rate: string;
    interest_amount: string;
    commission_amount: string;
    chq_amount: string;
    tds_amount: string;
  }[];
}> {
  const answer = await request.get(`/api/approvals/${id}`, { headers: await tokenFor(request, "owner") });
  expect(answer.status()).toBe(200);
  return answer.json();
}

/** Paise as the screen writes them ("1,234.50", Indian grouping). */
export const inr = (paise: bigint): string =>
  new Intl.NumberFormat("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(Number(paise) / 100);

/** "123.45" -> 12345n */
export const toPaise = (money: string): bigint => {
  const [whole, fraction = ""] = money.split(".");
  return BigInt(whole!) * 100n + BigInt(fraction.padEnd(2, "0").slice(0, 2));
};

/** Makes a pending Monthly report of the given securities, as the bookkeeper, through the API. */
export async function createReport(
  request: APIRequestContext,
  refs: readonly string[],
): Promise<{ id: string; refs: readonly string[] }> {
  const headers = await tokenFor(request, "bookkeeper");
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

/**
 * The number of pages in a PDF. It counts the `/Type /Page` objects and reads the page tree's
 * `/Count`, in the file as written and again in every Flate-compressed stream, so a PDF that keeps
 * its page objects in an object stream is counted too.
 */
export function pdfPageCount(pdf: Buffer): number {
  const texts = [pdf.toString("latin1")];
  for (const match of texts[0]!.matchAll(/stream\r?\n/g)) {
    const start = match.index! + match[0].length;
    const end = pdf.indexOf("endstream", start, "latin1");
    if (end < 0) continue;
    try {
      texts.push(inflateSync(pdf.subarray(start, end)).toString("latin1"));
    } catch {
      // not a Flate stream (an image, a font): nothing to read
    }
  }
  let most = 0;
  for (const text of texts) {
    most = Math.max(most, (text.match(/\/Type\s*\/Page(?![s\w])/g) ?? []).length);
    for (const m of text.matchAll(/\/Count\s+(\d+)/g)) most = Math.max(most, Number(m[1]));
  }
  return most;
}
