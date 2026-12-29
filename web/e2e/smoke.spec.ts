import { expect, test, type Page } from "@playwright/test";
import { credentialsOf, watchCsp, type RoleName } from "./support";

// One smoke per role on the demo ledger (Q97): sign in, the grid loads, one write (an owner and a
// bookkeeper edit a cell; a viewer sees no write control and a forced write is 403), then sign out.
// "Modify and save" and "approve" are in approvals.spec.ts (lane 4b-2).
// Every smoke also fails on any Content-Security-Policy violation the page reports.

async function signIn(page: Page, role: RoleName) {
  const { email, password } = credentialsOf(role);
  await page.goto("/");
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByTestId("signed-in-role")).toHaveText(`Signed in as ${role}`);
  await expect(page.getByText(/^Showing \d+ of \d+ securities\b/)).toBeVisible();
}

const firstAmountCell = (page: Page) => page.locator('.ag-row[row-index="0"] [col-id="amount"]').first();

// Each role types a value of its own. The roles share one ledger and one first row, so a value that
// two of them typed would be "no change" for the second: the grid sends no PATCH for it (review S1).
const TYPED = { owner: { typed: "123456", shown: "1,23,456" }, bookkeeper: { typed: "234567", shown: "2,34,567" } };

for (const role of ["owner", "bookkeeper"] as const) {
  test(`${role}: signs in, loads the grid, edits a cell, signs out`, async ({ page }) => {
    const csp = await watchCsp(page);
    await signIn(page, role);

    const before = (await firstAmountCell(page).innerText()).trim();
    await firstAmountCell(page).dblclick();
    const editor = page.locator(".ag-cell-inline-editing input");
    const saved = page.waitForResponse((r) => r.request().method() === "PATCH" && r.url().includes("/api/securities/"));
    await editor.fill(TYPED[role].typed);
    await editor.press("Enter");
    expect((await saved).status()).toBe(200);
    await expect(firstAmountCell(page)).not.toHaveText(before);

    // The write is on the server: a reload signs in again through the cookie and shows it.
    await page.reload();
    await expect(page.getByTestId("signed-in-role")).toHaveText(`Signed in as ${role}`);
    await expect(firstAmountCell(page)).toContainText(TYPED[role].shown);
    expect(await page.evaluate(() => localStorage.length + sessionStorage.length)).toBe(0);
    expect(await page.evaluate(() => document.cookie)).toBe(""); // the refresh cookie is HttpOnly

    await page.getByRole("button", { name: "Sign out" }).click();
    await expect(page.getByRole("button", { name: "Sign in" })).toBeVisible();
    await page.reload(); // the cookie is gone: no silent sign-in
    await expect(page.getByRole("button", { name: "Sign in" })).toBeVisible();
    expect(await page.context().cookies()).toEqual([]);
    expect(await csp()).toEqual([]);
  });
}

test("viewer: signs in, loads the grid, has no write control and a forced write is 403, signs out", async ({
  page,
  request,
}) => {
  const csp = await watchCsp(page);
  await signIn(page, "viewer");

  for (const name of ["New security", "Extend security", "Delete security"]) {
    await expect(page.getByRole("button", { name })).toHaveCount(0);
  }
  await expect(page.getByText(/read.?only/i)).toBeVisible();
  await firstAmountCell(page).dblclick();
  await expect(page.locator(".ag-cell-inline-editing")).toHaveCount(0);

  // The hiding is courtesy: the same write, sent anyway with the viewer's own token, is refused.
  const { email, password } = credentialsOf("viewer");
  const token = (await (await request.post("/api/auth/token", { data: { email, password } })).json()) as {
    access_token: string;
  };
  const headers = { Authorization: `Bearer ${token.access_token}` };
  const list = (await (await request.get("/api/securities?limit=1", { headers })).json()) as {
    items: { reference_id: string; row_version: number }[];
  };
  const security = list.items[0]!;
  const forced = await request.patch(`/api/securities/${security.reference_id}`, {
    headers: { ...headers, "If-Match": `"v${security.row_version}"` }, // a current version: only the role can refuse
    data: { amount: 1 },
  });
  expect(forced.status()).toBe(403);
  expect(((await forced.json()) as { code: string }).code).toBe("forbidden");

  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page.getByRole("button", { name: "Sign in" })).toBeVisible();
  expect(await csp()).toEqual([]);
});
