// @vitest-environment jsdom
// The owner's security record, Ask's key and Lock down on the account page (Q245 to Q247, Q249).
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, expect, it } from "vitest";
import { setTransportForTests } from "@/api/client";
import { TEXT } from "@/features/key/keyText";
import { KeyBanner } from "./KeyBanner";
import { AskKeySection, LockDownSection, SecurityRecord } from "./SecuritySections";

const KEY = "sk-or-made-up-0123456789";
const event = (action: string, by_you: boolean, user_number: number | null) => ({
  at: "2026-12-28T09:00:00Z",
  action,
  by_you,
  user_number,
});
let answers: Record<string, unknown>;
let sent: { route: string; body: unknown }[];

beforeEach(() => {
  sent = [];
  answers = {
    "GET /api/key/state": { state: "open", can_lock: true, idle_minutes: 15 },
    "GET /api/security/ask-key": { kept_in: null, in_env_file: false },
    "GET /api/security/activity": {
      since: "2026-12-27T09:00:00Z",
      to_check: 2,
      items: [event("sign_in_failed", false, null), event("deposits_exported", false, 2), event("signed_in", true, 1)],
    },
    "GET /api/account/key": { source: "file", version: 1, banner: null },
    "GET /api/key": { new_key_advised: true, moves: [] },
  };
  setTransportForTests((async (url: string, init: RequestInit) => {
    const route = `${init.method} ${url}`;
    sent.push({ route, body: init.body ? JSON.parse(String(init.body)) : null });
    const body = answers[route];
    return new Response(body === undefined ? null : JSON.stringify(body), { status: body === undefined ? 204 : 200 });
  }) as never);
});
afterEach(() => {
  cleanup();
  setTransportForTests(null);
});

const show = (children: ReactNode) =>
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      {children}
    </QueryClientProvider>,
  );

it("saves a pasted key, forgets it on the page, and can remove it", async () => {
  show(<AskKeySection />);
  await screen.findByText(/No key is set/);
  const box = screen.getByLabelText<HTMLInputElement>("OpenRouter key");
  expect(box.type).toBe("password");
  fireEvent.change(box, { target: { value: ` ${KEY} ` } });
  answers["GET /api/security/ask-key"] = { kept_in: "finhive", in_env_file: true };
  fireEvent.click(screen.getByRole("button", { name: "Save the key" }));

  await screen.findByText(/saved in FinHive, encrypted/);
  expect(sent).toContainEqual({ route: "PUT /api/security/ask-key", body: { api_key: KEY } });
  expect(box.value).toBe("");
  expect(screen.getByText(/delete the line OPENROUTER_API_KEY/)).toBeTruthy();
  fireEvent.click(await screen.findByRole("button", { name: "Remove the key" }));
  await waitFor(() => expect(sent.some((s) => s.route === "DELETE /api/security/ask-key")).toBe(true));
});

it("lists what happened and who did it", async () => {
  show(<SecurityRecord />);
  await screen.findByText(/Wrong password at sign-in \(unknown email\)/);
  expect(screen.getByText(/Exported the deposits \(user 2\)/)).toBeTruthy();
  expect(screen.getByText(/Signed in \(you\)/)).toBeTruthy();
});

it("asks before it locks down", async () => {
  show(<LockDownSection />);
  fireEvent.click(await screen.findByRole("button", { name: "Lock down" }));
  expect(sent.some((s) => s.route === "POST /api/key/lock-down")).toBe(false);
  fireEvent.click(await screen.findByRole("button", { name: "Lock down now" }));
  await waitFor(() => expect(sent.some((s) => s.route === "POST /api/key/lock-down")).toBe(true));
});

it("keeps asking for a new key, and says once what there is to check", async () => {
  show(<KeyBanner onOpen={() => undefined} />);
  await screen.findByText(/2 things to check in the security record/);
  expect(screen.getByText(TEXT.newKeyAdvised)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Seen" }));
  expect(screen.queryByText(/things to check/)).toBeNull();
  expect(screen.getByText(TEXT.newKeyAdvised)).toBeTruthy();
});
