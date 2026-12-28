// @vitest-environment jsdom
// Lane ASK-WEB (Q197): the real Ask FinHive panel. Each state the person can meet: an answer with
// thumbs, a proposal the owner confirms or cancels (and the bookkeeper and viewer cannot), "not set
// up", the daily and monthly limits, asking too fast, an outage, a stale or refused confirm, and
// (OWASP A05) a hostile answer staying text. The API is a stand-in `fetch`; no model is called.
import { readFileSync } from "node:fs";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setTransportForTests } from "@/api/client";
import type { AskResponse } from "@/api/types";
import { approvalsKey } from "@/features/approvals/useApprovals";
import { securitiesKey } from "@/features/securities/useSecurities";
import { AskPanel } from "./AskPanelLive";
import {
  DAILY_LIMIT,
  FAILED,
  MONTHLY_LIMIT,
  NOT_SET_UP,
  PERSONAL_LIMIT,
  PROPOSAL_CANCELLED,
  PROPOSAL_CONFIRMED,
  PROPOSAL_NOTHING_CHANGED,
  PROPOSAL_WAITING_OWNER,
  TOO_FAST,
  UNAVAILABLE,
} from "./askText";

const toast = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }));
vi.mock("sonner", () => ({ toast }));

const HOSTILE = "<img src=x onerror=alert(1)>";
const json = (body: unknown, status = 200) =>
  new Response(body === null ? null : JSON.stringify(body), {
    status,
    headers: { "Content-Type": status >= 400 ? "application/problem+json" : "application/json" },
  });
const problem = (status: number, code: string) =>
  json({ type: "about:blank", title: "server text that must not show", status, code, detail: "secret detail" }, status);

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
      reference_id: "2026_05_001",
      borrower_name: "zorbaxquill",
      depositor_name: "wendelmarsh",
      depositor_group: null,
      amount: 7654321,
      giving_date: "2026-04-01",
      due_date: "2026-04-01",
      extension_period: 3,
      extension_period_unit: "months",
      interest_rate: "12.00",
      commission_rate: "0.00",
      tds_flag: false,
      interest_amount: "0",
      commission_amount: "0",
      tds_amount: "0",
      chq_amount: "0",
      post_extension_giving_date: "2026-04-01",
      post_extension_due_date: "2026-07-01",
      paidoff_date: null,
      row_version: 1,
    },
  ],
} as unknown as NonNullable<AskResponse["proposal"]>;

const answered = (over: Partial<AskResponse> = {}): AskResponse => ({
  turn_id: "turn-1",
  outcome: "answered",
  answer: "There is one security in the book.",
  proposal: null,
  can_confirm: false,
  ...over,
});

let calls: { method: string; url: string; body: unknown; ifMatch: string | null }[];
let answers: Record<string, () => Response>;
let client: QueryClient;

beforeEach(() => {
  calls = [];
  answers = { "POST /api/agent/turns": () => json(answered()) };
  toast.success.mockClear();
  toast.error.mockClear();
  setTransportForTests(async (url, init = {}) => {
    const method = init.method ?? "GET";
    calls.push({
      method,
      url: String(url),
      body: init.body ? JSON.parse(String(init.body)) : undefined,
      ifMatch: new Headers(init.headers).get("If-Match"),
    });
    const answer = answers[`${method} ${url}`];
    return answer ? answer() : problem(404, "not_found");
  });
});
afterEach(() => {
  cleanup();
  setTransportForTests(null);
});

function show() {
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <AskPanel onClose={() => undefined} />
    </QueryClientProvider>,
  );
}

async function ask(question: string) {
  fireEvent.change(screen.getByLabelText("Ask a question or give a task"), { target: { value: question } });
  fireEvent.click(screen.getByRole("button", { name: "Ask" }));
}

const posted = (url: string) => calls.filter((c) => c.method === "POST" && c.url === url);

describe("asking", () => {
  it("sends the question, shows the answer, and empties the box", async () => {
    show();
    await ask("How many securities?");

    expect(await screen.findByText("There is one security in the book.")).toBeTruthy();
    expect(posted("/api/agent/turns")[0]!.body).toEqual({ question: "How many securities?" });
    expect((screen.getByLabelText("Ask a question or give a task") as HTMLTextAreaElement).value).toBe("");
  });

  it("will not send an empty question, and the box holds at most 2,000 characters", () => {
    show();
    expect((screen.getByRole("button", { name: "Ask" }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByLabelText("Ask a question or give a task").getAttribute("maxlength")).toBe("2000");
  });

  it("keeps a hostile answer as text, never as markup (A05)", async () => {
    answers["POST /api/agent/turns"] = () => json(answered({ answer: HOSTILE }));
    const { container } = show();
    await ask("anything");

    expect(await screen.findByText(HOSTILE)).toBeTruthy();
    expect(container.querySelector("img")).toBeNull();
  });

  it("rates an answer with the thumbs, and a thumbs down takes a note", async () => {
    answers["POST /api/agent/turns/turn-1/feedback"] = () => json(null, 204);
    show();
    await ask("How many securities?");
    await screen.findByText("There is one security in the book.");

    fireEvent.click(screen.getByRole("button", { name: "Poor answer" }));
    fireEvent.change(screen.getByLabelText(/What's missing/), { target: { value: "the due dates" } });
    fireEvent.click(screen.getByRole("button", { name: "Send" }));

    await waitFor(() => expect(posted("/api/agent/turns/turn-1/feedback")).toHaveLength(1));
    expect(posted("/api/agent/turns/turn-1/feedback")[0]!.body).toEqual({ rating: "down", note: "the due dates" });
    await waitFor(() => expect(toast.success).toHaveBeenCalled());
  });

  it("shows no thumbs under a turn that did not answer", async () => {
    answers["POST /api/agent/turns"] = () =>
      json(answered({ outcome: "budget_exhausted", answer: "I could not finish. Please ask a narrower question." }));
    show();
    await ask("a huge question");

    expect(await screen.findByText(/could not finish/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Good answer" })).toBeNull();
  });
});

describe("a proposal", () => {
  const withProposal = (can: boolean) =>
    (answers["POST /api/agent/turns"] = () =>
      json(answered({ answer: "I drafted that extension.", proposal: PROPOSAL, can_confirm: can })));

  it("shows the change and says nothing has changed yet, with Confirm and Cancel for the owner", async () => {
    withProposal(true);
    show();
    await ask("extend security 2026_05_001 by 3 months at 12 percent");

    const card = await screen.findByRole("region", { name: "Proposed change" });
    expect(within(card).getByText("zorbaxquill")).toBeTruthy();
    expect(within(card).getByText(PROPOSAL_NOTHING_CHANGED)).toBeTruthy();
    expect(within(card).getByRole("button", { name: "Confirm" })).toBeTruthy();
    expect(within(card).getByRole("button", { name: "Cancel" })).toBeTruthy();
    expect(posted("/api/agent/turns/turn-1/confirm")).toHaveLength(0); // a proposal does nothing alone
  });

  it("shows the card of a draft made before the turn stopped (a cap or an outage), with its fixed sentence", async () => {
    answers["POST /api/agent/turns"] = () =>
      json(
        answered({
          outcome: "llm_error",
          answer:
            "The assistant is unavailable right now. Please try again. A change drafted from this question is shown below.",
          proposal: PROPOSAL,
          can_confirm: true,
        }),
      );
    show();
    await ask("extend security 2026_05_001 by 3 months at 12 percent");

    const card = await screen.findByRole("region", { name: "Proposed change" });
    expect(within(card).getByRole("button", { name: "Cancel" })).toBeTruthy();
    expect(screen.getByText(/A change drafted from this question is shown below/)).toBeTruthy();
    expect(screen.queryByRole("alert")).toBeNull(); // not a failure: the person can see and cancel it
  });

  it("confirms with the proposal's version in If-Match, then refreshes the securities and the approvals", async () => {
    withProposal(true);
    answers["POST /api/agent/turns/turn-1/confirm"] = () =>
      json({ report_id: "RPT_20261218_1", status: "approved", row_version: 4 });
    show();
    const refresh = vi.spyOn(client, "invalidateQueries");
    await ask("extend it");
    fireEvent.click(await screen.findByRole("button", { name: "Confirm" }));

    expect(await screen.findByText(PROPOSAL_CONFIRMED)).toBeTruthy();
    expect(posted("/api/agent/turns/turn-1/confirm")[0]!.ifMatch).toBe('"v3"');
    expect(screen.queryByRole("button", { name: "Confirm" })).toBeNull();
    const keys = refresh.mock.calls.map((c) => JSON.stringify(c[0]?.queryKey));
    expect(keys).toContain(JSON.stringify(securitiesKey));
    expect(keys).toContain(JSON.stringify(approvalsKey));
  });

  it("cancels, and the securities are not refreshed", async () => {
    withProposal(true);
    answers["POST /api/agent/turns/turn-1/cancel"] = () =>
      json({ report_id: "RPT_20261218_1", status: "rejected", row_version: 4 });
    show();
    const refresh = vi.spyOn(client, "invalidateQueries");
    await ask("extend it");
    fireEvent.click(await screen.findByRole("button", { name: "Cancel" }));

    expect(await screen.findByText(PROPOSAL_CANCELLED)).toBeTruthy();
    expect(posted("/api/agent/turns/turn-1/cancel")[0]!.ifMatch).toBe('"v3"');
    expect(refresh.mock.calls.map((c) => JSON.stringify(c[0]?.queryKey))).not.toContain(JSON.stringify(securitiesKey));
  });

  it("gives a bookkeeper no Confirm: the change waits for the owner", async () => {
    withProposal(false);
    show();
    await ask("extend it");

    const card = await screen.findByRole("region", { name: "Proposed change" });
    expect(within(card).getByText(PROPOSAL_WAITING_OWNER)).toBeTruthy();
    expect(within(card).queryByRole("button", { name: "Confirm" })).toBeNull();
    expect(within(card).queryByRole("button", { name: "Cancel" })).toBeNull();
  });

  it("shows a viewer's answer with no proposal card at all", async () => {
    show();
    await ask("extend it");

    await screen.findByText("There is one security in the book.");
    expect(screen.queryByRole("region", { name: "Proposed change" })).toBeNull();
  });

  it.each([
    [409, "edit_conflict", /changed since you saw it/],
    [409, "not_pending", /already decided/],
    [409, "approval_conflicts", /stands in the way/],
    [403, "forbidden", /Your role cannot/],
    [404, "not_found", /is gone/],
    [500, "internal_error", /Nothing was changed/],
  ])("says why a confirm with %s %s did not go through, and keeps the proposal", async (status, code, words) => {
    withProposal(true);
    answers["POST /api/agent/turns/turn-1/confirm"] = () => problem(status as number, code as string);
    show();
    await ask("extend it");
    fireEvent.click(await screen.findByRole("button", { name: "Confirm" }));

    const alert = await screen.findByText(words as RegExp);
    expect(alert.textContent).not.toContain("server text that must not show");
    expect(alert.textContent).not.toContain("secret detail");
    expect(screen.getByRole("button", { name: "Confirm" })).toBeTruthy(); // can try again
  });
});

describe("a proposal that went out of date", () => {
  const withProposal = () =>
    (answers["POST /api/agent/turns"] = () =>
      json(answered({ answer: "I drafted that edit.", proposal: PROPOSAL, can_confirm: true })));

  it("offers to ask again after an edit_conflict, which drops the old proposal and asks the same question", async () => {
    withProposal();
    answers["POST /api/agent/turns/turn-1/confirm"] = () => problem(409, "edit_conflict");
    answers["POST /api/agent/turns/turn-1/cancel"] = () =>
      json({ report_id: "RPT_20261218_1", status: "rejected", row_version: 4 });
    show();
    await ask("rename it");
    fireEvent.click(await screen.findByRole("button", { name: "Confirm" }));
    expect(await screen.findByText(/changed since you saw it/)).toBeTruthy();

    answers["POST /api/agent/turns"] = () =>
      json(answered({ turn_id: "turn-2", answer: "Here is a fresh proposal.", proposal: PROPOSAL, can_confirm: true }));
    fireEvent.click(screen.getByRole("button", { name: "Ask again" }));

    expect(await screen.findByText("Here is a fresh proposal.")).toBeTruthy();
    expect(posted("/api/agent/turns/turn-1/cancel")).toHaveLength(1);
    expect(posted("/api/agent/turns").map((c) => c.body)).toEqual([
      { question: "rename it" },
      { question: "rename it" },
    ]);
    expect(screen.getByText(PROPOSAL_CANCELLED)).toBeTruthy(); // the old card is closed
  });

  it("offers no Ask again for a refusal that is not a conflict", async () => {
    withProposal();
    answers["POST /api/agent/turns/turn-1/confirm"] = () => problem(403, "forbidden");
    show();
    await ask("rename it");
    fireEvent.click(await screen.findByRole("button", { name: "Confirm" }));

    await screen.findByText(/Your role cannot/);
    expect(screen.queryByRole("button", { name: "Ask again" })).toBeNull();
  });
});

describe("when asking does not work", () => {
  // The client's zip holds no docs folder, so the message must say all of it.
  it("says who can set it up, and names the screen where the key is saved", () => {
    expect(NOT_SET_UP).not.toMatch(/the person who runs this service|docs\/|\.env/);
    expect(NOT_SET_UP).toContain("under Account settings, in Ask FinHive's key");
    const account = readFileSync("src/features/account/SecuritySections.tsx", "utf8");
    expect(account).toContain("Ask FinHive's key</h2>");
  });

  it("says that a question does not carry on from the one before", () => {
    show();
    expect(screen.getByText(/Each question is answered on its own/)).toBeTruthy();
  });

  it("the first words name both lists", () => {
    show();
    expect(screen.getByText(/^Ask about the securities and the deposits, or ask for a change/)).toBeTruthy();
  });

  it("says that there is no key as soon as the panel opens, before any question", async () => {
    answers["GET /api/agent/status"] = () => json({ set_up: false });
    show();

    expect((await screen.findByRole("alert")).textContent).toBe(NOT_SET_UP);
    expect((screen.getByLabelText("Ask a question or give a task") as HTMLTextAreaElement).disabled).toBe(true);
    expect(calls.filter((c) => c.method === "POST")).toEqual([]);
  });

  it.each([
    ["set up", () => json({ set_up: true })],
    ["not known", () => problem(500, "internal_error")],
  ])("the box is open when the status is %s", async (_name, status) => {
    answers["GET /api/agent/status"] = status;
    show();
    await waitFor(() => expect(calls.some((c) => c.url === "/api/agent/status")).toBe(true));
    await ask("How many securities?");

    expect(await screen.findByText("There is one security in the book.")).toBeTruthy();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it.each([
    ["ask_not_set_up", 503, NOT_SET_UP],
    ["daily_limit_reached", 429, DAILY_LIMIT],
    ["personal_limit_reached", 429, PERSONAL_LIMIT],
    ["monthly_limit_reached", 429, MONTHLY_LIMIT],
  ])("%s: says so and stops the box until the page is reloaded", async (code, status, words) => {
    answers["POST /api/agent/turns"] = () => problem(status as number, code as string);
    show();
    await ask("How many securities?");

    expect((await screen.findByRole("alert")).textContent).toBe(words);
    expect((screen.getByLabelText("Ask a question or give a task") as HTMLTextAreaElement).disabled).toBe(true);
    expect((screen.getByRole("button", { name: "Ask" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it.each([
    ["rate_limited", 429, TOO_FAST],
    ["ask_unavailable", 503, UNAVAILABLE],
    ["internal_error", 500, FAILED],
  ])("%s: says so and lets the person try again", async (code, status, words) => {
    answers["POST /api/agent/turns"] = () => problem(status as number, code as string);
    show();
    await ask("How many securities?");

    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toBe(words);
    expect((screen.getByLabelText("Ask a question or give a task") as HTMLTextAreaElement).disabled).toBe(false);
    expect((screen.getByLabelText("Ask a question or give a task") as HTMLTextAreaElement).value).toBe(
      "How many securities?",
    ); // the question is kept
  });
});
