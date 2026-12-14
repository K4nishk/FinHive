// @vitest-environment jsdom
// Lane DEL (Q117 to Q123): the countdown's wording at its boundaries, the owner's Delete with the
// confirm text word for word, the report leaving the cached lists without a reload, what a 409 says,
// and (OWASP A05) a hostile string staying text in the new component.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { setTransportForTests } from "@/api/client";
import type { ApiReportStatus, ReportDetail, Role } from "@/api/types";
import { approvalsKey } from "@/features/approvals/useApprovals";
import { addMonthsIst, countdown, deleteQuestion, ReportLifecycle } from "./ReportLifecycle";
import { ReportSheet } from "./ReportPrintPage";

const state = vi.hoisted(() => ({ role: "owner" as Role }));
vi.mock("@/auth/role", () => ({ useRole: () => ({ role: state.role, setRole: () => undefined }) }));
const toasts = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }));
vi.mock("sonner", () => ({ toast: toasts }));

const HOUR = 3_600_000;
const DAY = 24 * HOUR;
const NOW = Date.parse("2026-08-31T10:00:00Z");
const at = (ms: number) => new Date(NOW + ms).toISOString();
const HOSTILE = "<img src=x onerror=alert(1)>";

beforeAll(() => {
  globalThis.ResizeObserver ??= class {
    observe() {}
    unobserve() {}
    disconnect() {}
  } as unknown as typeof ResizeObserver;
});
beforeEach(() => {
  state.role = "owner";
  toasts.success.mockReset();
  toasts.error.mockReset();
});
afterEach(() => {
  cleanup();
  setTransportForTests(null);
});

describe("the countdown wording", () => {
  const text = (status: ApiReportStatus, ms: number) => countdown(status, at(ms), NOW)?.text;

  it("pending: whole days, then hours under a day", () => {
    expect(text("pending", 89 * DAY + 23 * HOUR)).toBe("Expires in 89 d");
    expect(text("pending", DAY)).toBe("Expires in 1 d");
    expect(text("pending", DAY - 1)).toBe("Expires in 23 h");
    expect(text("pending", 5 * HOUR + 59 * 60_000)).toBe("Expires in 5 h");
    expect(text("pending", HOUR - 1)).toBe("Expires in under 1 h");
  });

  it("rejected: days and hours", () => {
    expect(text("rejected", 6 * DAY + 4 * HOUR + 30 * 60_000)).toBe("Deletes in 6 d 4 h");
    expect(text("rejected", 7 * DAY)).toBe("Deletes in 7 d 0 h");
    expect(text("rejected", 3 * HOUR)).toBe("Deletes in 3 h");
  });

  it("approved and reverted: months while 30 days or more remain, then days and hours", () => {
    // 31 Aug + 6 calendar months is 28 Feb (the server's clamp): six whole months, then five.
    expect(countdown("approved", "2027-02-28T10:00:00Z", NOW)?.text).toBe("Deletes in 6 mo");
    expect(countdown("approved", "2027-02-28T09:59:00Z", NOW)?.text).toBe("Deletes in 5 mo");
    expect(text("reverted", 30 * DAY)).toBe("Deletes in 1 mo");
    expect(text("reverted", 30 * DAY - 1)).toBe("Deletes in 29 d 23 h");
    expect(text("approved", 6 * DAY + 4 * HOUR)).toBe("Deletes in 6 d 4 h");
  });

  it("is red in the last 7 days only, whatever the status", () => {
    for (const status of ["pending", "approved", "rejected", "reverted"] as const) {
      expect(countdown(status, at(7 * DAY), NOW)?.urgent).toBe(false);
      expect(countdown(status, at(7 * DAY - 1), NOW)?.urgent).toBe(true);
    }
  });

  it("shows nothing for a report with no expiry, and never a negative time", () => {
    expect(countdown("approved", null, NOW)).toBeNull();
    expect(countdown("approved", "not a date", NOW)).toBeNull();
    expect(text("rejected", -5 * DAY)).toBe("Deletes in under 1 h");
  });
});

describe("India's calendar (N3), as the server counts", () => {
  it("adds calendar months from the IST date, not the UTC one, and clamps on it", () => {
    // 02:00 IST on 1 Mar is 28 Feb 20:30 UTC: six months on is 1 Sep IST, not 28 Aug
    expect(addMonthsIst(new Date("2027-02-28T20:30:00Z"), 6).toISOString()).toBe("2027-08-31T20:30:00.000Z");
    // 31 Aug 15:30 IST is 31 Aug in both: it clamps to 28 Feb
    expect(addMonthsIst(new Date("2026-08-31T10:00:00Z"), 6).toISOString()).toBe("2027-02-28T10:00:00.000Z");
  });

  it("counts a fresh six-month approval from 1 Mar IST as 6 mo, not 5", () => {
    const decided = Date.parse("2027-02-28T20:30:00Z"); // 1 Mar 02:00 IST
    expect(countdown("approved", "2027-08-31T20:30:00Z", decided)?.text).toBe("Deletes in 6 mo");
  });

  it("the print banner dates the expiry on India's calendar", () => {
    const report = {
      report_id: "RPT_20270228_001",
      status: "pending",
      mode: "Monthly",
      actor: "FORM",
      created_at: "2027-02-28T20:30:00Z",
      expires_at: "2027-05-31T20:30:00Z", // 1 Jun 02:00 IST
      records: [],
    } as unknown as ReportDetail;
    const hostZone = process.env.TZ;
    process.env.TZ = "UTC"; // a computer outside India still prints India's date
    try {
      render(<ReportSheet report={report} />);
      expect(screen.getByText(/Pending approval: not final/).textContent).toBe(
        "Pending approval: not final, expires 1/6/2027",
      );
    } finally {
      if (hostZone === undefined) delete process.env.TZ;
      else process.env.TZ = hostZone;
    }
  });
});

describe("the confirm wording (Q120)", () => {
  it("is word for word per status", () => {
    expect(deleteQuestion({ report_id: "42", status: "approved" })).toBe(
      "Delete report 42? Loans keep their new dates. Undo goes away here and on the desktop. This can't be undone.",
    );
    expect(deleteQuestion({ report_id: "42", status: "rejected" })).toBe("Delete report 42? This can't be undone.");
    expect(deleteQuestion({ report_id: "42", status: "reverted" })).toBe("Delete report 42? This can't be undone.");
  });
});

const ID = "RPT_20260831_7";

function report(status: ApiReportStatus, reportId = ID) {
  return { report_id: reportId, status, row_version: 3, expires_at: at(5 * DAY) };
}

function setup(status: ApiReportStatus, reportId = ID) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const other = { ...report("approved", "RPT_20260831_8") };
  client.setQueryData([...approvalsKey, "list", status], [report(status, reportId), other]);
  client.setQueryData([...approvalsKey, "history", "all"], {
    pages: [{ items: [report(status, reportId), other], next_cursor: null }],
    pageParams: [null],
  });
  client.setQueryData([...approvalsKey, "detail", reportId], report(status, reportId));
  const onDeleted = vi.fn();
  render(
    <QueryClientProvider client={client}>
      <ReportLifecycle report={report(status, reportId)} onDeleted={onDeleted} now={NOW} />
    </QueryClientProvider>,
  );
  return { client, onDeleted };
}

function answer(status: number, body?: unknown) {
  const calls: { url: string; init: RequestInit }[] = [];
  setTransportForTests(async (url, init) => {
    calls.push({ url: String(url), init: init ?? {} });
    if (String(url).startsWith("/api/approvals")) return new Response(JSON.stringify({ items: [] }), { status: 200 });
    return body === undefined
      ? new Response(null, { status })
      : new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/problem+json" } });
  });
  return calls;
}

const ids = (list: unknown) => (list as { report_id: string }[] | undefined)?.map((r) => r.report_id);

describe("Delete", () => {
  it.each(["approved", "rejected", "reverted"] as const)("the owner sees it on a %s report", (status) => {
    setup(status);
    expect(screen.getByRole("button", { name: "Delete" })).toBeTruthy();
    expect(screen.getByText("Deletes in 5 d 0 h").dataset.urgent).toBe("true");
  });

  it("is not offered on a pending report, which shows its countdown only", () => {
    setup("pending");
    expect(screen.queryByRole("button", { name: "Delete" })).toBeNull();
    expect(screen.getByText("Expires in 5 d")).toBeTruthy();
  });

  it.each(["bookkeeper", "viewer"] as const)("a %s sees no Delete", (role) => {
    state.role = role;
    setup("approved");
    expect(screen.queryByRole("button", { name: "Delete" })).toBeNull();
    expect(screen.getByText("Deletes in 5 d 0 h")).toBeTruthy();
  });

  it("asks with the exact words, sends DELETE with If-Match, and the report leaves every list at once", async () => {
    const calls = answer(204);
    const { client, onDeleted } = setup("approved");

    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    expect(await screen.findByText(deleteQuestion(report("approved")))).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));

    await waitFor(() => expect(onDeleted).toHaveBeenCalledOnce());
    const sent = calls.find((c) => c.init.method === "DELETE")!;
    expect(sent.url).toBe(`/api/reports/${ID}`);
    expect(new Headers(sent.init.headers).get("If-Match")).toBe('"v3"');
    expect(ids(client.getQueryData([...approvalsKey, "list", "approved"]))).toEqual(["RPT_20260831_8"]);
    const history = client.getQueryData<{ pages: { items: unknown }[] }>([...approvalsKey, "history", "all"]);
    expect(ids(history?.pages[0]?.items)).toEqual(["RPT_20260831_8"]);
    expect(client.getQueryData([...approvalsKey, "detail", ID])).toBeUndefined();
    expect(toasts.success).toHaveBeenCalledWith(`${ID} deleted.`);
  });

  it.each([
    [
      409,
      { code: "reject_first", title: "t", status: 409, type: "about:blank" },
      `${ID} is pending. Reject it first, then delete it.`,
    ],
    [
      409,
      { code: "edit_conflict", title: "t", status: 409, type: "about:blank", current_version: 4 },
      `${ID} changed since you opened it. The latest version is shown. Nothing was deleted.`,
    ],
    [
      412,
      { code: "precondition_failed", title: "t", status: 412, type: "about:blank" },
      `${ID} changed since you opened it. The latest version is shown. Nothing was deleted.`,
    ],
    [403, { code: "forbidden", title: "t", status: 403, type: "about:blank" }, "Only an owner can delete a report."],
  ])("a %i says what happened and the report stays listed", async (status, body, said) => {
    answer(status, body);
    const { client, onDeleted } = setup("rejected");

    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    fireEvent.click(await screen.findByRole("button", { name: "Delete" }));

    await waitFor(() => expect(toasts.error).toHaveBeenCalledWith(said));
    expect(onDeleted).not.toHaveBeenCalled();
    expect(ids(client.getQueryData([...approvalsKey, "list", "rejected"]))).toContain(ID);
  });

  it("a 404 (gone already, by its expiry) takes it off the screen and says so", async () => {
    answer(404, { code: "not_found", title: "t", status: 404, type: "about:blank" });
    const { client, onDeleted } = setup("rejected");

    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    fireEvent.click(await screen.findByRole("button", { name: "Delete" }));

    await waitFor(() => expect(toasts.error).toHaveBeenCalledWith(`${ID} is already gone.`));
    expect(onDeleted).toHaveBeenCalledOnce();
    expect(ids(client.getQueryData([...approvalsKey, "list", "rejected"]))).toEqual(["RPT_20260831_8"]);
  });
});

describe("hostile text stays text (OWASP A05)", () => {
  it("a report id written like markup shows as typed in the dialog and makes no element", async () => {
    setup("approved", HOSTILE);
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    const question = await screen.findByText(deleteQuestion(report("approved", HOSTILE)));
    expect(question.textContent).toContain(HOSTILE);
    expect(document.querySelector("img")).toBeNull();
    expect(document.querySelector("[onerror]")).toBeNull();
  });
});
