import { expect, test } from "@playwright/test";
import { signInAs, watchCsp } from "./support";

// Q209: the owner keeps a deposit beside the securities: add one, see it after a reload, and see
// that the Securities grid does not hold it. It adds a row of its own and touches no other spec's.
const NAME = "e2e deposit borrower";

test("owner: adds a deposit, which stays out of the securities", async ({ page }) => {
  const csp = await watchCsp(page);
  await signInAs(page, "owner");
  await page.getByTitle("Deposits", { exact: true }).click();
  await expect(page.getByText(/^Showing \d+ of \d+ deposits\b/)).toBeVisible();

  await page.getByRole("button", { name: "New Deposit" }).click();
  await page.getByLabel("Borrower", { exact: true }).fill(NAME);
  await page.getByLabel("Borrower group").fill("e2e group");
  await page.getByLabel("Depositor", { exact: true }).fill("e2e depositor");
  await page.getByLabel("Amount (₹, whole rupees)").fill("7654");
  await page.getByRole("button", { name: "Save deposit" }).click();
  await page.getByLabel("Search all columns").fill(NAME);
  await expect(page.locator('.ag-row [col-id="reference_id"]').first()).toHaveText(/^D\d{4}_\d{2}_\d+$/);

  await page.reload();
  await expect(page.getByTestId("signed-in-role")).toHaveText("Signed in as owner");
  await expect(page.getByText(/^Showing \d+ of \d+ securities\b/)).toBeVisible();
  await page.getByLabel("Search all columns").fill(NAME);
  await expect(page.getByText(/^Showing 0 of \d+ securities\b/)).toBeVisible();
  expect(await csp()).toEqual([]);
});
