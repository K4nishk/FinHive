import { expect, test } from "@playwright/test";
import { createReport, openApproval, openScreen, signInAs, tokenFor, usableLoans, watchCsp } from "./support";

// Q97, lane 4b-2: Modify and save, approve, the viewer's read-only view, and the print view. Every
// spec makes its OWN report through the API first, from its own loans (an offset of its own in the
// list), so no spec depends on another (lane rule 21). Each also fails on any CSP violation.

test("the bookkeeper sends a report, modifies one row and saves; the owner approves it", async ({ page, request }) => {
  const csp = await watchCsp(page);
  const headers = await tokenFor(request, "bookkeeper");
  const loans = (await usableLoans(request, headers)).slice(40); // this spec's loans: from 40 on
  const group = loans.find(
    (l) => l.borrower_group && loans.filter((x) => x.borrower_group === l.borrower_group).length >= 2,
  )!;
  const [first, second] = loans.filter((l) => l.borrower_group === group.borrower_group);

  // The bookkeeper picks a borrower group, keeps two loans, and sends the report.
  await signInAs(page, "bookkeeper");
  await openScreen(page, "Reports");
  await page.getByLabel("Borrower group").fill(group.borrower_group!);
  await expect(page.getByLabel(`Include ${first!.reference_id}`)).toBeVisible();
  for (const box of await page.getByRole("checkbox", { name: /^Include / }).all()) {
    const name = (await box.getAttribute("aria-label")) ?? "";
    if (![first, second].some((l) => name === `Include ${l!.reference_id}`)) await box.uncheck();
  }
  const created = page.waitForResponse((r) => r.request().method() === "POST" && r.url().endsWith("/api/reports"));
  await page.getByRole("button", { name: /Send for approval/ }).click();
  expect((await created).status()).toBe(201);
  const id = ((await (await created).json()) as { report_id: string }).report_id;
  await expect(page.getByRole("status").filter({ hasText: id })).toBeVisible();

  // Modify one row: 10 days. Its new figures come from the server before anything is saved.
  await openApproval(page, id);
  await page.getByRole("button", { name: /Modify/ }).click();
  await page.getByLabel(`Period for ${first!.reference_id}`).fill("10");
  await page.getByLabel(`Unit for ${first!.reference_id}`).selectOption("days");
  await expect(page.locator(`tr[data-record="${first!.reference_id}"]`)).not.toContainText("…");
  await expect(page.getByRole("button", { name: /Approve/ })).toBeDisabled(); // Q81: an unsaved change
  const saved = page.waitForResponse(
    (r) => r.request().method() === "PUT" && r.url().includes(`/api/reports/${id}/records`),
  );
  await page.getByRole("button", { name: "Save changes" }).click();
  expect((await saved).status()).toBe(200);
  await expect(page.getByTestId("modified-by")).toHaveText(/^Modified by bookkeeper, \d{2} [A-Z][a-z]{2} \d{2}:\d{2}$/);
  await expect(page.getByLabel("Report mode")).toHaveText("Both"); // months and days together (Q103)
  await expect(page.locator(`tr[data-record="${first!.reference_id}"]`)).toContainText("3 months → 10 days");
  await expect(page.getByRole("button", { name: /Approve/ })).toHaveCount(0); // the bookkeeper cannot decide
  await page.getByRole("button", { name: "Sign out" }).click();

  // The owner approves it.
  await signInAs(page, "owner");
  await openApproval(page, id);
  await expect(page.getByTestId("modified-by")).toContainText("Modified by bookkeeper");
  await page.getByRole("button", { name: /^Approve/ }).click();
  const approved = page.waitForResponse(
    (r) => r.request().method() === "POST" && r.url().endsWith(`/api/approvals/${id}/approve`),
  );
  await page.getByRole("alertdialog").getByRole("button", { name: "Approve" }).click();
  expect((await approved).status()).toBe(200);
  const owner = await tokenFor(request, "owner");
  const after = (await (await request.get(`/api/approvals/${id}`, { headers: owner })).json()) as {
    status: string;
    mode: string;
    decided_by_role: string;
  };
  expect(after).toMatchObject({ status: "approved", mode: "Both", decided_by_role: "owner" });
  expect(await csp()).toEqual([]);
});

test("the viewer sees the report and no control", async ({ page, request }) => {
  const csp = await watchCsp(page);
  const { id } = await createReport(request, 20);
  await signInAs(page, "viewer");
  await openApproval(page, id);
  await expect(page.locator("tr[data-record]").first()).toBeVisible();
  for (const name of [/Modify/, /Approve/, /Reject/, /Revert/]) {
    await expect(page.getByRole("button", { name })).toHaveCount(0);
  }
  await openScreen(page, "Reports");
  await expect(page.getByRole("group", { name: "Calculator" })).toHaveCount(0);
  await expect(page.getByRole("group", { name: "History" }).getByText(id)).toBeVisible();
  expect(await csp()).toEqual([]);
});

test("the print view: A4 landscape page, the header and the rows, and no CSP violation", async ({ page, request }) => {
  const csp = await watchCsp(page);
  const { id, refs } = await createReport(request, 30);
  await signInAs(page, "owner");
  await openApproval(page, id);
  await page.getByRole("button", { name: /^Print/ }).click();
  await expect(page).toHaveURL(new RegExp(`/reports/${id}/print$`)); // the id, nothing else
  const sheet = page.getByRole("article", { name: "Loan interest report" });
  await expect(sheet).toBeVisible();
  await expect(sheet.getByText("Pending approval: not final")).toBeVisible();
  for (const label of ["Report", "Mode", "Status", "Created", "Last modified", "Approved"]) {
    await expect(sheet.locator("dt", { hasText: new RegExp(`^${label}$`) })).toBeVisible();
  }
  await expect(sheet.getByText(id, { exact: true })).toBeVisible();
  for (const ref of refs) await expect(sheet.locator(`tr[data-record="${ref}"]`)).toBeVisible();
  await expect(sheet.getByText("Totals")).toBeVisible();
  // On paper the toolbar is gone.
  await page.emulateMedia({ media: "print" });
  await expect(page.getByRole("button", { name: "Back" })).toBeHidden();
  await page.emulateMedia({ media: "screen" });
  // The same page opens on a reload (the server answers the path with the app), and Back leaves it.
  await page.reload();
  await expect(sheet).toBeVisible();
  await page.getByRole("button", { name: "Back" }).click();
  await expect(page).toHaveURL(/\/$/);
  expect(await csp()).toEqual([]);
});

test("the print view's page size is A4 landscape, in the PDF Chromium makes from it", async ({
  page,
  request,
  browserName,
}) => {
  test.skip(browserName !== "chromium", "page.pdf() is Chromium only; WebKit's print is checked by hand (INSIGHTS)");
  const { id } = await createReport(request, 36);
  await signInAs(page, "owner");
  await page.goto(`/reports/${id}/print`);
  await expect(page.getByRole("article", { name: "Loan interest report" })).toBeVisible();
  const pdf = await page.pdf({ preferCSSPageSize: true });
  const box = /\/MediaBox\s*\[\s*0\s+0\s+([\d.]+)\s+([\d.]+)\s*\]/.exec(pdf.toString("latin1"));
  expect(box).not.toBeNull();
  const [width, height] = [Number(box![1]), Number(box![2])];
  expect(width).toBeGreaterThan(height); // landscape
  expect(Math.round(width)).toBeGreaterThanOrEqual(841); // A4: 841.9 x 595.3 points
  expect(Math.round(width)).toBeLessThanOrEqual(842);
});
