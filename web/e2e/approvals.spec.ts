import { expect, test } from "@playwright/test";
import {
  createReport,
  detailOf,
  inr,
  SECURITIES,
  openApproval,
  openScreen,
  pdfPageCount,
  signInAs,
  toPaise,
  tokenFor,
  watchCsp,
} from "./support";

// Q97, lane 4b-2: Modify and save, approve, the viewer's read-only view, and the print view. Every
// spec makes its OWN report (the first through the screens, the others through the API) from a pair
// of securities of its own (SECURITIES in support.ts), so no spec depends on another (lane rule 21). Each also
// fails on any CSP violation.

test("the bookkeeper sends a report, modifies one row and saves; the owner approves it", async ({ page, request }) => {
  const csp = await watchCsp(page);
  const [first, second] = SECURITIES.approve.refs;

  // The bookkeeper picks the borrower group: exactly these two securities come back, and both are sent.
  await signInAs(page, "bookkeeper");
  await openScreen(page, "Reports");
  await page.getByLabel("Borrower group").fill(SECURITIES.approve.group);
  // The rate boxes start empty (Q115): no rows are worked out until both are typed.
  await page.getByLabel("Annual Interest Rate (%)").fill("2");
  await page.getByLabel("Annual Commission Rate (%)").fill("0");
  await expect(page.getByLabel(`Include ${first}`)).toBeVisible();
  await expect(page.getByLabel(`Include ${second}`)).toBeVisible();
  await expect(page.getByRole("checkbox", { name: /^Include / })).toHaveCount(2);
  const created = page.waitForResponse((r) => r.request().method() === "POST" && r.url().endsWith("/api/reports"));
  await page.getByRole("button", { name: /Send for approval/ }).click();
  expect((await created).status()).toBe(201);
  const id = ((await (await created).json()) as { report_id: string }).report_id;
  await expect(page.getByRole("status").filter({ hasText: id })).toBeVisible();

  // Modify one row: 10 days. Its new figures come from the server before anything is saved.
  await openApproval(page, id);
  await page.getByRole("button", { name: /Modify/ }).click();
  await page.getByLabel(`Period for ${first}`).fill("10");
  await page.getByLabel(`Unit for ${first}`).click();
  await page.getByRole("menuitemradio", { name: "Days" }).click();
  await expect(page.locator(`tr[data-record="${first}"]`)).not.toContainText("…");
  const saved = page.waitForResponse(
    (r) => r.request().method() === "PUT" && r.url().includes(`/api/reports/${id}/records`),
  );
  await page.getByRole("button", { name: "Save changes" }).click();
  expect((await saved).status()).toBe(200);
  await expect(page.getByTestId("modified-by")).toHaveText(/^Modified by bookkeeper, \d{2} [A-Z][a-z]{2} \d{2}:\d{2}$/);
  await expect(page.getByLabel("Report mode")).toHaveText("Both"); // months and days together (Q103)
  await expect(page.locator(`tr[data-record="${first}"]`)).toContainText("3M → 10D");
  await expect(page.getByRole("button", { name: /Approve/ })).toHaveCount(0); // the bookkeeper cannot decide
  await page.getByRole("button", { name: "Sign out" }).click();

  // The owner approves it.
  await signInAs(page, "owner");
  await openApproval(page, id);
  await expect(page.getByTestId("modified-by")).toContainText("Modified by bookkeeper");

  // Q81, as the owner (only the owner has Approve): an open draft with no change leaves Approve on,
  // one unsaved change turns it off, and Cancel drops the draft and turns it back on.
  await page.getByRole("button", { name: /Modify/ }).click();
  await expect(page.getByRole("button", { name: /^Approve/ })).toBeEnabled();
  await page.getByLabel(`Period for ${second}`).fill("5");
  await expect(page.getByRole("button", { name: /^Approve/ })).toBeDisabled();
  await page.getByRole("button", { name: "Cancel", exact: true }).click();
  await expect(page.getByRole("button", { name: /^Approve/ })).toBeEnabled();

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
  const { id } = await createReport(request, SECURITIES.viewer.refs);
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

test("the print view: A4 portrait page, the header and the rows, and no CSP violation", async ({ page, request }) => {
  const csp = await watchCsp(page);
  const { id, refs } = await createReport(request, SECURITIES.print.refs);
  await signInAs(page, "owner");
  await openApproval(page, id);
  await page.getByRole("button", { name: /^Print/ }).click();
  await expect(page).toHaveURL(new RegExp(`/reports/${id}/print$`)); // the id, nothing else
  const sheet = page.getByRole("article", { name: "Security interest report" });
  await expect(sheet).toBeVisible();
  // Q190: the title, the one total rate, a centred borrower heading, the client's nine columns, a footer.
  await expect(sheet.getByRole("heading", { level: 1 })).toHaveText(`Interest Report ${id}`);
  await expect(sheet.getByTestId("report-rate")).toHaveText(/^Total Annual Interest rate = \d+(\.\d+)?%$/);
  // SECURITIES.print is two securities of two borrowers (b7, b8) in the e2e ledger: one heading each.
  const borrowers = sheet.getByTestId("print-borrower");
  await expect(borrowers).toHaveText(["b7", "b8"]);
  for (const heading of await borrowers.all()) await expect(heading).toHaveCSS("text-align", "center");
  // No banner and no expiry date on paper.
  await expect(sheet.getByText("Pending approval")).toHaveCount(0);
  await expect(sheet).not.toContainText(/expire/i);
  // Q190a: one subtotal for each borrower, then one grand total.
  await expect(sheet.getByTestId("subtotal-row")).toHaveCount(2);
  await expect(sheet.getByTestId("totals-row")).toHaveCount(1);
  // The footer is Mode, Modified and Status, once, and carries no rate.
  const reference = sheet.getByTestId("report-reference");
  await expect(reference).toHaveCount(1);
  for (const label of ["Mode", "Modified", "Status"]) {
    await expect(reference.locator("dt", { hasText: new RegExp(`^${label}$`) })).toBeVisible();
  }
  await expect(reference).not.toContainText(/%|rate/i);
  for (const ref of refs) await expect(sheet.locator(`tr[data-record="${ref}"]`)).toBeVisible();
  await expect(sheet.locator("section.print-section").first().locator("thead tr:last-child th")).toHaveText([
    "Amount",
    "Depositor",
    "Date",
    "Period",
    "New_Due",
    "Interest",
    "TDS",
    "CHQ",
    "Commission",
  ]);
  for (const ref of refs) await expect(sheet).not.toContainText(ref); // no Ref ID on paper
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

test("the print view's page size is A4 portrait, in the PDF Chromium makes from it", async ({
  page,
  request,
  browserName,
}) => {
  test.skip(browserName !== "chromium", "page.pdf() is Chromium only; WebKit's print is checked by hand (INSIGHTS)");
  const { id } = await createReport(request, SECURITIES.pdf.refs);
  await signInAs(page, "owner");
  await page.goto(`/reports/${id}/print`);
  await expect(page.getByRole("article", { name: "Security interest report" })).toBeVisible();
  const pdf = await page.pdf({ preferCSSPageSize: true });
  const box = /\/MediaBox\s*\[\s*0\s+0\s+([\d.]+)\s+([\d.]+)\s*\]/.exec(pdf.toString("latin1"));
  expect(box).not.toBeNull();
  const [width, height] = [Number(box![1]), Number(box![2])];
  expect(height).toBeGreaterThan(width); // portrait
  expect(Math.round(height)).toBeGreaterThanOrEqual(841); // A4: 595.3 x 841.9 points
  expect(Math.round(height)).toBeLessThanOrEqual(842);
});

test("the bookkeeper changes a row's Annual Interest Rate in Modify: the commission follows, the row is worked out again, and one PUT saves it", async ({
  page,
  request,
}) => {
  const csp = await watchCsp(page);
  const { id, refs } = await createReport(request, SECURITIES.rate.refs); // 2 + 1: a total rate of 3
  const [first, second] = refs;
  const before = await detailOf(request, id);
  const amount = before.records.find((r) => r.reference_id === first)!.amount;
  await signInAs(page, "bookkeeper");
  await openApproval(page, id);

  // The rate inputs exist only while Modify is open.
  await expect(page.getByLabel(`Annual Interest Rate (%) for ${first}`)).toHaveCount(0);
  await page.getByRole("button", { name: /Modify/ }).click();
  await expect(page.getByLabel(`Annual Interest Rate (%) for ${first}`)).toHaveValue("2");
  await expect(page.getByLabel(`Annual Commission Rate (%) for ${first}`)).toHaveText("1");

  // The commission shows total less interest as you type, and the row is worked out by the server.
  await page.getByLabel(`Annual Interest Rate (%) for ${first}`).fill("1.5");
  await expect(page.getByLabel(`Annual Commission Rate (%) for ${first}`)).toHaveText("1.5");
  await expect(page.locator(`tr[data-record="${first}"]`)).not.toContainText("…");
  const interest = ((amount * 1.5 * 3) / 1200).toFixed(2); // 3 months at 1.5% p.a.
  await expect(page.locator(`tr[data-record="${first}"]`)).toContainText(inr(toPaise(interest)));

  // An interest rate above the total blocks Save, with the reason.
  await page.getByLabel(`Annual Interest Rate (%) for ${first}`).fill("3.5");
  await expect(page.getByRole("alert")).toContainText("Annual Interest Rate must be a number from 0 to 3");
  await expect(page.getByRole("button", { name: "Save changes" })).toBeDisabled();
  await page.getByLabel(`Annual Interest Rate (%) for ${first}`).fill("1.5");

  const saved = page.waitForResponse(
    (r) => r.request().method() === "PUT" && r.url().includes(`/api/reports/${id}/records`),
  );
  await page.getByRole("button", { name: "Save changes" }).click();
  const answer = await saved;
  expect(answer.status()).toBe(200);
  expect(answer.request().postDataJSON()).toEqual({
    rows: [
      {
        record_id: expect.any(Number),
        extension_period: 3,
        extension_period_unit: "months",
        tds_flag: false,
        interest_rate: "1.5", // no commission rate: the server sets it
      },
    ],
  });
  await expect(page.getByTestId("modified-by")).toHaveText(/^Modified by bookkeeper, /);

  // The server holds the new split, the total unchanged, and only this row moved.
  const after = await detailOf(request, id);
  const one = after.records.find((r) => r.reference_id === first)!;
  const two = after.records.find((r) => r.reference_id === second)!;
  expect([one.interest_rate, one.commission_rate]).toEqual(["1.50", "1.50"]);
  expect(one.interest_amount).toBe(interest);
  expect(one.commission_amount).toBe(interest);
  expect([two.interest_rate, two.commission_rate]).toEqual(["2.00", "1.00"]);
  // Out of Modify the rate inputs are gone again.
  await expect(page.getByLabel(`Annual Interest Rate (%) for ${first}`)).toHaveCount(0);
  expect(await csp()).toEqual([]);
});

test("the print view of a three-borrower report: a Borrower heading and subtotal per section A to Z, the grand total, the footer after it, and each borrower after the first on a new page", async ({
  page,
  request,
  browserName,
}) => {
  const csp = await watchCsp(page);
  const { id, refs } = await createReport(request, SECURITIES.sections.refs); // b9, b10, b6: one row each
  const detail = await detailOf(request, id);
  const names = detail.records
    .map((r) => r.borrower_name)
    .sort((a, b) => a.localeCompare(b, "en", { sensitivity: "base" }));
  await signInAs(page, "owner");
  await page.goto(`/reports/${id}/print`);
  const sheet = page.getByRole("article", { name: "Security interest report" });
  await expect(sheet).toBeVisible();

  // One section per borrower, A to Z, each under a centred heading of the name alone (Q190, Q191). The one
  // total rate (2 + 1) is said once, under the title. Each section ends with a subtotal (Q190a).
  const headings = sheet.getByTestId("print-borrower");
  await expect(headings).toHaveCount(3);
  await expect(headings).toHaveText(names); // the name alone, in capitals by CSS (Q191)
  await expect(sheet.getByTestId("report-rate")).toHaveText("Total Annual Interest rate = 3%");
  await expect(sheet.getByTestId("subtotal-row")).toHaveCount(3);
  for (const record of detail.records) {
    const section = sheet.locator("section.print-section", {
      has: page.locator(`tr[data-record="${record.reference_id}"]`),
    });
    await expect(section.getByTestId("print-borrower")).toHaveText(record.borrower_name);
    await expect(section.locator(`tr[data-record="${record.reference_id}"]`)).toContainText(
      inr(toPaise(record.interest_amount)),
    );
    await expect(section.locator(`tr[data-record="${record.reference_id}"]`)).toContainText(
      inr(BigInt(record.amount) * 100n),
    );
    await expect(section.getByTestId("subtotal-row")).toContainText(inr(toPaise(record.interest_amount)));
    await expect(section.getByTestId("subtotal-row")).toContainText(inr(BigInt(record.amount) * 100n));
  }
  // The grand total is the sum and ends the last table; the footer comes once, after it.
  const sum = (pick: (r: (typeof detail.records)[number]) => string) =>
    detail.records.reduce((total, r) => total + toPaise(pick(r)), 0n);
  const grand = sheet.getByTestId("totals-row");
  await expect(grand).toContainText(inr(sum((r) => r.interest_amount)));
  await expect(grand).toContainText(inr(sum((r) => r.chq_amount)));
  await expect(sheet.getByTestId("report-reference")).toHaveCount(1);
  const order = await sheet.evaluate((root) => {
    const at = (selector: string) => root.querySelector(selector)!;
    const follows = (a: Element, b: Element) =>
      Boolean(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING);
    const tables = [...root.querySelectorAll("table")];
    const headings = [...root.querySelectorAll("[data-testid=print-borrower]")];
    return {
      headingAboveItsTable: headings.every((h, i) => follows(h, tables[i]!)),
      grandEndsLastTable: tables[tables.length - 1]!.contains(at("[data-testid=totals-row]")),
      referenceAfterGrand: follows(at("[data-testid=totals-row]"), at("[data-testid=report-reference]")),
      referenceBeforeTitle: follows(at("[data-testid=report-reference]"), at("h1")),
    };
  });
  expect(order).toEqual({
    headingAboveItsTable: true,
    grandEndsLastTable: true,
    referenceAfterGrand: true,
    referenceBeforeTitle: false,
  });
  for (const ref of refs) await expect(sheet).not.toContainText(ref);

  // The print rules, as the browser computes them (Chromium and WebKit): a break before each section
  // after the first, and a header group that repeats when a table runs onto another page.
  await page.emulateMedia({ media: "print" });
  const rules = await sheet.evaluate((root) => {
    const sections = [...root.querySelectorAll("section.print-section")];
    const before = (el: Element) => {
      const style = getComputedStyle(el) as CSSStyleDeclaration & { breakBefore?: string; pageBreakBefore?: string };
      return style.breakBefore || style.pageBreakBefore || "";
    };
    return {
      first: before(sections[0]!),
      rest: sections.slice(1).map(before),
      thead: getComputedStyle(root.querySelector("thead")!).display,
    };
  });
  expect(["auto", ""]).toContain(rules.first);
  for (const value of rules.rest) expect(["page", "always"]).toContain(value);
  expect(rules.thead).toBe("table-header-group");

  // Chromium can print to PDF: three sections cannot fit on fewer than three pages. page.pdf() uses
  // the emulated media, so it must run while "print" is still emulated (with "screen" it printed the
  // on-screen layout, Back and Print buttons included, on one page).
  if (browserName === "chromium") {
    const pages = pdfPageCount(await page.pdf({ preferCSSPageSize: true }));
    expect(pages, "one page per borrower").toBeGreaterThanOrEqual(3);
  }
  await page.emulateMedia({ media: "screen" });
  expect(await csp()).toEqual([]);
});
