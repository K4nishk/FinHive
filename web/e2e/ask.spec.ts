import { expect, test, type Page, type Route } from "@playwright/test";
import { signInAs, watchCsp, type RoleName } from "./support";

// Lane ASK-WEB (Q197): the Ask FinHive tab, against a FAKED agent API. The sign-in and the grid are
// the real e2e server's; only `/api/agent/turns...` is answered by the test (`page.route`), so no
// model is called, no key is needed and the shared ledger is never touched (lane rule 21: no spec
// depends on another). The faked proposal is a made-up approval: its confirm and cancel are faked
// too, so nothing in any ledger moves. Each spec also fails on any CSP violation.

const PROPOSAL = {
  report_id: "RPT_20261218_1",
  mode: "Monthly",
  status: "pending",
  actor: "AGENT",
  record_count: 1,
  created_at: "2026-12-18T10:00:00Z",
  updated_at: "2026-12-18T10:00:00Z",
  row_version: 3,
  conflict_ref_ids: [],
  records: [
    {
      id: 1,
      report_id: "RPT_20261218_1",
      reference_id: "2099_01_001",
      borrower_name: "made up borrower",
      depositor_name: "made up depositor",
      amount: 500000,
      due_date: "2099-04-01",
      post_extension_due_date: "2099-07-01",
      extension_period: 3,
      extension_period_unit: "months",
    },
  ],
};

type Fake = { status: number; body: unknown };
const problem = (status: number, code: string): Fake => ({
  status,
  body: { type: "about:blank", title: "x", status, code },
});

async function fakeAgent(
  page: Page,
  answers: { ask: Fake; confirm?: Fake; cancel?: Fake },
): Promise<{ confirmed: () => string | null; asked: () => number }> {
  let ifMatch: string | null = null;
  let asked = 0;
  const reply = (route: Route, fake: Fake) =>
    route.fulfill({
      status: fake.status,
      contentType: fake.status >= 400 ? "application/problem+json" : "application/json",
      body: JSON.stringify(fake.body),
    });
  await page.route("**/api/agent/status", (route) => reply(route, { status: 200, body: { set_up: true } }));
  await page.route("**/api/agent/turns", (route) => {
    asked += 1;
    return reply(route, answers.ask);
  });
  await page.route("**/api/agent/turns/*/confirm", (route) => {
    ifMatch = route.request().headers()["if-match"] ?? null;
    return reply(route, answers.confirm ?? problem(404, "not_found"));
  });
  await page.route("**/api/agent/turns/*/cancel", (route) => reply(route, answers.cancel ?? problem(404, "not_found")));
  return { confirmed: () => ifMatch, asked: () => asked };
}

async function askOne(page: Page, role: RoleName, question: string) {
  await signInAs(page, role);
  await page.getByTitle("Ask FinHive", { exact: true }).click();
  await page.getByLabel("Ask a question or give a task").fill(question);
  await page.getByRole("button", { name: "Ask", exact: true }).click();
}

test("every role asks a question and gets the answer", async ({ page }) => {
  const csp = await watchCsp(page);
  await fakeAgent(page, {
    ask: {
      status: 200,
      body: {
        turn_id: "t1",
        outcome: "answered",
        answer: "There are 600 securities.",
        proposal: null,
        can_confirm: false,
      },
    },
  });

  await askOne(page, "viewer", "How many securities are there?");

  await expect(page.getByText("There are 600 securities.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Good answer" })).toBeVisible();
  await expect(page.getByRole("region", { name: "Proposed change" })).toHaveCount(0);
  expect(await csp()).toEqual([]);
});

test("the owner confirms a proposal: it names the version it saw and the card says it is done", async ({ page }) => {
  const csp = await watchCsp(page);
  const agent = await fakeAgent(page, {
    ask: {
      status: 200,
      body: { turn_id: "t2", outcome: "answered", answer: "I drafted that.", proposal: PROPOSAL, can_confirm: true },
    },
    confirm: { status: 200, body: { report_id: PROPOSAL.report_id, status: "approved", row_version: 4 } },
  });

  await askOne(page, "owner", "Extend security 2099_01_001 by 3 months at 12 percent");
  const card = page.getByRole("region", { name: "Proposed change" });
  await expect(card).toContainText("Nothing has changed yet");
  const answered = page.waitForResponse((r) => r.url().endsWith("/confirm"));
  await card.getByRole("button", { name: "Confirm" }).click();
  expect((await answered).status()).toBe(200);

  await expect(card).toContainText("Confirmed. The change was made.");
  expect(agent.confirmed()).toBe('"v3"');
  expect(await csp()).toEqual([]);
});

test("the owner cancels a proposal", async ({ page }) => {
  const csp = await watchCsp(page);
  await fakeAgent(page, {
    ask: {
      status: 200,
      body: { turn_id: "t3", outcome: "answered", answer: "I drafted that.", proposal: PROPOSAL, can_confirm: true },
    },
    cancel: { status: 200, body: { report_id: PROPOSAL.report_id, status: "rejected", row_version: 4 } },
  });

  await askOne(page, "owner", "Extend security 2099_01_001 by 3 months at 12 percent");
  await page
    .getByRole("region", { name: "Proposed change" })
    .getByRole("button", { name: "Cancel", exact: true })
    .click();

  await expect(page.getByRole("region", { name: "Proposed change" })).toContainText("Cancelled. Nothing was changed.");
  expect(await csp()).toEqual([]);
});

test("the bookkeeper sees the proposal with no Confirm: it waits for the owner", async ({ page }) => {
  const csp = await watchCsp(page);
  await fakeAgent(page, {
    ask: {
      status: 200,
      body: { turn_id: "t4", outcome: "answered", answer: "I drafted that.", proposal: PROPOSAL, can_confirm: false },
    },
  });

  await askOne(page, "bookkeeper", "Extend security 2099_01_001 by 3 months at 12 percent");

  const card = page.getByRole("region", { name: "Proposed change" });
  await expect(card).toContainText("waiting for the owner");
  await expect(card.getByRole("button", { name: "Confirm" })).toHaveCount(0);
  expect(await csp()).toEqual([]);
});

for (const [code, status, words] of [
  ["ask_not_set_up", 503, "Ask FinHive is not set up yet"],
  ["daily_limit_reached", 429, "The daily limit for the AI service is reached"],
] as const) {
  test(`${code}: the tab says so and stops asking`, async ({ page }) => {
    const csp = await watchCsp(page);
    const agent = await fakeAgent(page, { ask: problem(status, code) });

    await askOne(page, "owner", "How many securities are there?");

    await expect(page.getByRole("alert")).toContainText(words);
    await expect(page.getByLabel("Ask a question or give a task")).toBeDisabled();
    expect(agent.asked()).toBe(1);
    expect(await csp()).toEqual([]);
  });
}
