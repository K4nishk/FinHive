// @vitest-environment jsdom
// Lane KEYDUE (Q199): the hosted key's countdown on Account settings and its banners at 30, 7 and 2 days
// before the due date and when overdue. The owner sees them; the other roles do not (their screen has no key
// section, and the API answers them 403). The desktop's key status has no `hosted` field and reads as before.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { setTransportForTests } from "@/api/client";
import type { KeyStatus } from "@/api/accountSettings";
import type { Role } from "@/api/types";
import { formatDate } from "@/lib/utils";
import { AccountSettings } from "./AccountSettings";
import { countdownText, keyBanner } from "./accountText";
import { KeyBanner } from "./KeyBanner";

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": status >= 400 ? "application/problem+json" : "application/json" },
  });
const problem = (status: number, code: string) =>
  json({ type: "about:blank", title: "x", status, code, detail: "server detail text" }, status);

const DUE = "2027-01-01";
const on = formatDate(DUE);
function hosted(banner: KeyStatus["banner"], days_left: number): KeyStatus {
  return {
    source: "environment",
    version: 1,
    rotated_on: "2026-01-01",
    due_on: DUE,
    banner,
    backup_exported_on: null,
    backup_due: false,
    backup_outdated: false,
    hosted: true,
    days_left,
  };
}
const DESKTOP: KeyStatus = {
  source: "file",
  version: 1,
  rotated_on: null,
  due_on: "2027-03-15",
  banner: null,
  backup_exported_on: null,
  backup_due: false,
  backup_outdated: false,
};

let calls: string[];
let key: () => Response;

beforeAll(() => {
  globalThis.ResizeObserver ??= class {
    observe() {}
    unobserve() {}
    disconnect() {}
  } as unknown as typeof ResizeObserver;
});
beforeEach(() => {
  calls = [];
  key = () => json(DESKTOP);
  setTransportForTests(async (url, init = {}) => {
    const method = init.method ?? "GET";
    calls.push(`${method} ${url}`);
    if (method === "GET" && url === "/api/account/key") return key();
    if (method === "GET" && url === "/api/account")
      return json({ user_number: 1, role: "owner", pending_expires_at: null });
    if (method === "GET" && url === "/api/account/team") return json({ members: [] });
    return problem(404, "not_found");
  });
});
afterEach(() => {
  cleanup();
  setTransportForTests(null);
  vi.unstubAllGlobals();
});

function wrap(node: React.ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{node}</QueryClientProvider>);
}

describe("the words for a hosted key", () => {
  it("counts the days to the due date, and says today and overdue plainly", () => {
    expect(countdownText(hosted(null, 365))).toBe(`Key rotation due in 365 days (${on})`);
    expect(countdownText(hosted("due_30", 30))).toBe(`Key rotation due in 30 days (${on})`);
    expect(countdownText(hosted("due_2", 1))).toBe(`Key rotation due in 1 day (${on})`);
    expect(countdownText(hosted("due_2", 0))).toBe(`Key rotation is due today (${on})`);
    expect(countdownText(hosted("overdue", -1))).toBe(`Key rotation is overdue by 1 day (${on})`);
    expect(countdownText(hosted("overdue", -12))).toBe(`Key rotation is overdue by 12 days (${on})`);
  });

  it("shows no countdown for the desktop's key", () => {
    expect(countdownText(DESKTOP)).toBeNull();
    expect(countdownText(undefined)).toBeNull();
  });

  it.each([
    ["due_30", 30, "info", `The hosted encryption key is due for rotation in 30 days (${on}).`],
    ["due_7", 7, "warning", `The hosted encryption key is due for rotation in 7 days (${on}).`],
    ["due_2", 2, "warning", `The hosted encryption key is due for rotation in 2 days (${on}).`],
    ["due_2", 0, "warning", `The hosted encryption key is due for rotation today (${on}).`],
  ] as const)("the %s banner at %i days left", (stage, left, tone, text) => {
    expect(keyBanner(hosted(stage, left))).toEqual({ tone, text, guide: true });
  });

  it("the overdue banner names the due date and links the steps", () => {
    expect(keyBanner(hosted("overdue", -3))).toEqual({
      tone: "warning",
      text: `The hosted encryption key is overdue for rotation (due ${on}). Follow the rotation steps now.`,
      guide: true,
    });
  });

  it("shows no banner more than 30 days out, and leaves the desktop's words alone", () => {
    expect(keyBanner(hosted(null, 200))).toBeNull();
    expect(keyBanner({ banner: "due_soon", due_on: "2027-03-15" })?.text).toContain("due for rotation on");
  });
});

describe("Account settings for a hosted key (owner)", () => {
  it("shows the countdown and the date, and says the rotation is the owner's", async () => {
    key = () => json(hosted("due_7", 7));
    wrap(<AccountSettings role="owner" />);
    expect((await screen.findByTestId("key-countdown")).textContent).toBe(`Key rotation due in 7 days (${on})`);
    expect(screen.getByRole("status").textContent).toContain("is due for rotation in 7 days");
    expect(screen.getByText("the server's secret store")).toBeTruthy();
    expect(screen.getByText(/rotated once a year, by you, with the rotation job/)).toBeTruthy();
    expect(screen.queryByText(/every 90 days/)).toBeNull();
    expect((screen.getByRole("button", { name: "Rotate now" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("shows the stage banner at each stage and none far out", async () => {
    for (const [stage, left] of [
      ["due_30", 30],
      ["due_7", 7],
      ["due_2", 2],
      ["overdue", -4],
    ] as const) {
      key = () => json(hosted(stage, left));
      const view = wrap(<AccountSettings role="owner" />);
      const banner = await screen.findByRole("status");
      expect(banner.textContent).toContain(stage === "overdue" ? "is overdue for rotation" : `in ${left} days`);
      view.unmount();
    }
    key = () => json(hosted(null, 300));
    wrap(<AccountSettings role="owner" />);
    await screen.findByTestId("key-countdown");
    expect(screen.queryByRole("status")).toBeNull();
  });

  it("keeps the desktop's two lines and its 90-day sentence", async () => {
    wrap(<AccountSettings role="owner" />);
    expect(await screen.findByText("the key file FinHive made")).toBeTruthy(); // the status has loaded
    expect(screen.getByText(/rotates the key every 90 days/)).toBeTruthy();
    expect(screen.queryByTestId("key-countdown")).toBeNull();
  });
});

describe("the other roles", () => {
  it.each(["bookkeeper", "viewer"] as Role[])(
    "a %s sees no key section, no countdown and asks nothing",
    async (role) => {
      key = () => json(hosted("due_2", 2));
      wrap(<AccountSettings role={role} />);
      await screen.findByText(/You are user/);
      expect(screen.queryByTestId("key-countdown")).toBeNull();
      expect(screen.queryByText(/due for rotation/)).toBeNull();
      expect(calls).not.toContain("GET /api/account/key");
    },
  );

  it("the app-wide banner shows nothing when the server answers 403, as it does to them", async () => {
    key = () => problem(403, "forbidden");
    wrap(<KeyBanner onOpen={() => undefined} />);
    await waitFor(() => expect(calls).toContain("GET /api/account/key"));
    await new Promise((r) => setTimeout(r, 20));
    expect(screen.queryByRole("status")).toBeNull();
  });
});

describe("the app-wide banner for the owner", () => {
  it.each([
    ["due_30", 30, "in 30 days"],
    ["due_7", 7, "in 7 days"],
    ["due_2", 2, "in 2 days"],
    ["overdue", -1, "is overdue for rotation"],
  ] as const)("shows the %s stage", async (stage, left, words) => {
    key = () => json(hosted(stage, left));
    wrap(<KeyBanner onOpen={() => undefined} />);
    expect((await screen.findByRole("status")).textContent).toContain(words);
    expect(screen.getByRole("button", { name: "Account settings" })).toBeTruthy();
  });

  it("shows nothing more than 30 days out", async () => {
    key = () => json(hosted(null, 100));
    wrap(<KeyBanner onOpen={() => undefined} />);
    await waitFor(() => expect(calls).toContain("GET /api/account/key"));
    await new Promise((r) => setTimeout(r, 20));
    expect(screen.queryByRole("status")).toBeNull();
  });
});
