import { expect, test, type APIRequestContext } from "@playwright/test";
import { openScreen, signInAs, tokenFor, watchCsp } from "./support";

// Lane DEL (Q117 to Q123): the owner deletes a rejected report it made itself; the bookkeeper sees
// the countdown and no Delete. Each spec makes and rejects its OWN report, through the API, from
// securities no other spec uses, and waits for each response before it checks (lane rule 21).
const SECURITIES = { owner: ["2026_02_007", "2026_02_008"], bookkeeper: ["2026_02_009"] } as const;

/** A pending Monthly report of `refs`, made by `role` through the API, then rejected by the owner. */
async function rejectedReport(
  request: APIRequestContext,
  role: "owner" | "bookkeeper",
  refs: readonly string[],
): Promise<string> {
  const made = await request.post("/api/reports", {
    headers: await tokenFor(request, role),
    data: {
      mode: "Monthly",
      interest_rate: "2",
      commission_rate: "1",
      extension_period: 3,
      records: refs.map((reference_id) => ({ reference_id })),
    },
  });
  expect(made.status()).toBe(201);
  const id = ((await made.json()) as { report_id: string }).report_id;
  const owner = await tokenFor(request, "owner");
  const read = await request.get(`/api/approvals/${id}`, { headers: owner });
  const rejected = await request.post(`/api/approvals/${id}/reject`, {
    headers: { ...owner, "If-Match": read.headers()["etag"]! },
  });
  expect(rejected.status()).toBe(200);
  return id;
}

async function openRejected(page: import("@playwright/test").Page, id: string): Promise<void> {
  await openScreen(page, "Approvals");
  await page.getByRole("tab", { name: "Rejected" }).click();
  await page.getByRole("button", { name: new RegExp(id) }).click();
  await expect(page.getByRole("heading", { name: id })).toBeVisible();
}

test("the owner deletes a rejected report it made itself, and it leaves the list without a reload", async ({
  page,
  request,
}) => {
  const csp = await watchCsp(page);
  const id = await rejectedReport(request, "owner", SECURITIES.owner);
  await signInAs(page, "owner");
  await openRejected(page, id);

  const lifecycle = page.getByTestId("report-lifecycle");
  await expect(lifecycle).toContainText(/Deletes in 6 d \d{1,2} h/); // 7 days from the rejection, red
  await lifecycle.getByRole("button", { name: "Delete" }).click();
  const dialog = page.getByRole("alertdialog");
  await expect(dialog).toContainText(`Delete report ${id}? This can't be undone.`);
  const deleted = page.waitForResponse(
    (r) => r.request().method() === "DELETE" && r.url().endsWith(`/api/reports/${id}`),
  );
  await dialog.getByRole("button", { name: "Delete" }).click();
  expect((await deleted).status()).toBe(204);

  await expect(page.getByRole("button", { name: new RegExp(id) })).toHaveCount(0); // no reload
  await expect(page.getByRole("heading", { name: id })).toHaveCount(0);
  const gone = await request.get(`/api/approvals/${id}`, { headers: await tokenFor(request, "owner") });
  expect(gone.status()).toBe(404);
  expect(await csp()).toEqual([]);
});

test("the bookkeeper sees the countdown and no Delete; the server refuses its delete too", async ({
  page,
  request,
}) => {
  const csp = await watchCsp(page);
  const id = await rejectedReport(request, "bookkeeper", SECURITIES.bookkeeper);
  await signInAs(page, "bookkeeper");
  await openRejected(page, id);

  const lifecycle = page.getByTestId("report-lifecycle");
  await expect(lifecycle).toContainText(/Deletes in 6 d \d{1,2} h/);
  await expect(lifecycle.getByRole("button", { name: "Delete" })).toHaveCount(0);

  // Hiding is courtesy: the same delete, sent anyway with the bookkeeper's own token, is refused.
  const headers = await tokenFor(request, "bookkeeper");
  const read = await request.get(`/api/approvals/${id}`, { headers });
  const forced = await request.delete(`/api/reports/${id}`, {
    headers: { ...headers, "If-Match": read.headers()["etag"]! },
  });
  expect(forced.status()).toBe(403);
  expect((await request.get(`/api/approvals/${id}`, { headers })).status()).toBe(200);
  expect(await csp()).toEqual([]);
});
