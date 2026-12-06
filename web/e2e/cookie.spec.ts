import { expect, test } from "@playwright/test";
import { credentialsOf } from "./support";

// Lane 4b-1's cookie decision, proven in a real browser (run it in Chromium and WebKit):
//   1. what the server really sets on http://127.0.0.1 is accepted, kept, and sent back on reload;
//   2. whether a Secure cookie would also be accepted there is recorded, not asserted (it differs
//      by browser, which is why the server sets Secure only on https).

test("the refresh cookie is stored HttpOnly, SameSite=Strict, scoped to /api/auth and not Secure over http", async ({
  page,
}) => {
  const { email, password } = credentialsOf("viewer");
  await page.goto("/");
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByTestId("signed-in-role")).toBeVisible();

  const [cookie] = await page.context().cookies();
  expect(cookie).toMatchObject({
    name: "finhive_refresh",
    httpOnly: true,
    secure: false,
    sameSite: "Strict",
    path: "/api/auth",
  });
  await page.reload();
  await expect(page.getByTestId("signed-in-role")).toBeVisible(); // sent back: silent sign-in
});

test("experiment: is a Secure cookie accepted on http://127.0.0.1 in this browser", async ({ page, browserName }) => {
  await page.goto("/");
  const accepted = await page.evaluate(() => {
    document.cookie = "probe_secure=1; Secure; SameSite=Strict; Path=/";
    return document.cookie.includes("probe_secure");
  });
  test.info().annotations.push({ type: `secure-over-http-127.0.0.1 (${browserName})`, description: String(accepted) });
  console.log(`Secure cookie over http://127.0.0.1 in ${browserName}: ${accepted ? "accepted" : "REFUSED"}`);
});
