import { expect, test, type Page } from "@playwright/test";
import { credentialsOf, watchCsp, type RoleName } from "./support";

// Lane W-ACCT (Q134 to Q153): Account settings on the real API. Written by the lane, run by the owner.
//
// The specs share one ledger and one credentials file (rule 21), so this spec never finishes a
// password change (it confirms "I saved it" but never signs in with the new one, so the old one stays)
// and never confirms a reset (it cancels). "Rotate now" changes no password: it ends the sessions,
// and every spec signs in for itself.

async function signIn(page: Page, role: RoleName) {
  const { email, password } = credentialsOf(role);
  await page.goto("/");
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByTestId("signed-in-role")).toHaveText(`Signed in as ${role}`);
}

async function openAccount(page: Page) {
  await page.getByRole("button", { name: "Account settings" }).first().click();
  await expect(page.getByRole("heading", { name: "Account settings" })).toBeVisible();
}

// Q182 (step-up): the key backup asks for the owner's own password, and "Done" ("I wrote down the 6
// words") is what clears the fresh-backup banner (Q183). Waits for both answers before it checks.
async function downloadKeyBackup(page: Page) {
  await page.getByRole("button", { name: "Download key backup" }).click();
  const ask = page.getByRole("dialog", { name: "Download a key backup" });
  await expect(ask.getByRole("button", { name: "Download" })).toBeDisabled();
  await ask.getByLabel("Your password").fill(credentialsOf("owner").password);
  const exported = page.waitForResponse(
    (r) => r.url().endsWith("/api/account/key/backup") && r.request().method() === "POST",
  );
  const download = page.waitForEvent("download");
  await ask.getByRole("button", { name: "Download" }).click();
  expect((await exported).status()).toBe(200); // this spec's own download, answered before the check
  expect((await download).suggestedFilename()).toMatch(/^finhive-key-backup-\d{4}-\d{2}-\d{2}\.json$/);
  const dialog = page.getByRole("dialog", { name: "Key backup passphrase" });
  await expect(dialog.getByLabel("Passphrase")).toHaveText("***");
  await expect(dialog.getByRole("button", { name: "Done" })).toBeDisabled();
  await dialog.getByLabel("I wrote down the 6 words").check();
  const saved = page.waitForResponse(
    (r) => r.url().endsWith("/api/account/key/backup/saved") && r.request().method() === "POST",
  );
  await dialog.getByRole("button", { name: "Done" }).click();
  expect((await saved).status()).toBe(204);
  await expect(page.getByRole("dialog")).toHaveCount(0);
}

test("a viewer sees only Your password, and a new password waits masked until Reveal", async ({ page }) => {
  const csp = await watchCsp(page);
  await signIn(page, "viewer");
  await openAccount(page);
  await expect(page.getByRole("heading", { name: "Team passwords" })).toHaveCount(0);
  await expect(page.getByRole("heading", { name: "Encryption key" })).toHaveCount(0);

  await page.getByLabel("Current password").fill(credentialsOf("viewer").password);
  await page.getByRole("button", { name: "Make a new password" }).click();
  const dialog = page.getByRole("dialog", { name: "Your new password" });
  await expect(dialog.getByLabel("New password")).toHaveText("***");
  await dialog.getByRole("button", { name: "Reveal" }).click();
  await expect(dialog.getByLabel("New password")).toHaveText(/^[a-z-]+(\.[a-z-]+){4}$/);
  await expect(page.getByLabel("Current password")).toHaveValue("");
  await dialog.getByLabel("I saved it in a safe place").check();
  await dialog.getByRole("button", { name: "Done" }).click();
  await expect(page.getByText(/Sign in with your new password once/)).toBeVisible();

  // Never signed in with: the old password still works (the other specs rely on it). The top bar's
  // "Sign out", not this page's "Sign out now" (that one says "Sign in with your new password").
  await page.getByRole("button", { name: "Sign out", exact: true }).click();
  await signIn(page, "viewer");
  expect(await csp()).toEqual([]);
});

test("a wrong current password is refused and keeps the session", async ({ page }) => {
  await signIn(page, "bookkeeper");
  await openAccount(page);
  await page.getByLabel("Current password").fill("not-the-password-at-all");
  await page.getByRole("button", { name: "Make a new password" }).click();
  await expect(page.getByRole("alert")).toHaveText("The current password is wrong.");
  await expect(page.getByTestId("signed-in-role")).toHaveText("Signed in as bookkeeper");
});

test("the owner sees the team, and a reset asks for the owner's password first (cancelled here)", async ({ page }) => {
  await signIn(page, "owner");
  await openAccount(page);
  await expect(page.getByRole("heading", { name: "Team passwords" })).toBeVisible();
  const { email } = credentialsOf("bookkeeper");
  const row = page.getByRole("row", { name: new RegExp(email.replace(".", "\\.")) });
  await row.getByRole("button", { name: "Reset password" }).click();
  const confirm = page.getByRole("dialog", { name: `Reset the password of ${email}?` });
  await expect(confirm.getByLabel("Your password")).toBeVisible(); // Q182: step-up
  await expect(confirm.getByRole("button", { name: "Reset password" })).toBeDisabled();
  await confirm.getByRole("button", { name: "Cancel" }).click();
  await expect(page.getByRole("dialog")).toHaveCount(0);
});

test("the owner downloads a key backup with their password and sees its passphrase once", async ({ page }) => {
  await signIn(page, "owner");
  await openAccount(page);
  await downloadKeyBackup(page);
});

test("Rotate now asks first, signs the owner out, then asks for a fresh key backup", async ({ page }) => {
  await signIn(page, "owner");
  await openAccount(page);
  await expect(page.getByText("Version")).toBeVisible();
  await page.getByRole("button", { name: "Rotate now" }).click();
  const confirm = page.getByRole("alertdialog");
  await expect(confirm).toContainText("Every FinHive Web session ends, yours too");
  await confirm.getByRole("button", { name: "Rotate now" }).click();
  await expect(page.getByText("The encryption key was rotated. Sign in again.")).toBeVisible();
  await signIn(page, "owner"); // the same password: a rotation changes none
  await expect(page.getByText(/^Showing \d+ of \d+ securities\b/)).toBeVisible(); // the ledger still reads

  // Q149: the app-wide banner asks for a fresh key backup, and links to the guide (Q141, Q142).
  const ask = page.getByRole("status").filter({ hasText: "Download a new key backup" });
  await expect(ask).toBeVisible();
  await expect(ask.getByRole("link", { name: "How key rotation works" })).toHaveAttribute(
    "href",
    "https://github.com/K4nishk/FinHive/blob/development/docs/security/key-rotation.md",
  );
  await openAccount(page);
  await downloadKeyBackup(page); // Q183: the banner goes only after "Done"
  await expect(page.getByRole("status").filter({ hasText: "Download a new key backup" })).toHaveCount(0);
});
