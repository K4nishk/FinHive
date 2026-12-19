// @vitest-environment jsdom
// Lane KEYDUE (Q199): the owner's reminder address list on Account settings (hosted key only). Add, remove
// and list; at most 5; a refusal says one plain sentence; an address is text, travels in a body, and is never
// in a URL. The other roles never ask for the list.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError, setTransportForTests } from "@/api/client";
import type { KeyReminders, KeyStatus } from "@/api/accountSettings";
import type { Role } from "@/api/types";
import { AccountSettings } from "./AccountSettings";
import { failureText } from "./accountText";

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": status >= 400 ? "application/problem+json" : "application/json" },
  });
const problem = (status: number, code: string) =>
  json({ type: "about:blank", title: "x", status, code, detail: "server detail text" }, status);

const HOSTILE = "<img src=x onerror=alert(1)>@example.org";
const HOSTED: KeyStatus = {
  source: "environment",
  version: 1,
  rotated_on: "2026-01-01",
  due_on: "2027-01-01",
  banner: null,
  backup_exported_on: null,
  backup_due: false,
  hosted: true,
  days_left: 200,
};
const list = (addresses: string[], over: Partial<KeyReminders> = {}): KeyReminders => ({
  addresses,
  max_addresses: 5,
  available: true,
  email_configured: true,
  ...over,
});

let calls: { method: string; url: string; body: unknown }[];
let status: KeyStatus;
let stored: KeyReminders;
let putAnswer: (() => Response) | null;

beforeAll(() => {
  globalThis.ResizeObserver ??= class {
    observe() {}
    unobserve() {}
    disconnect() {}
  } as unknown as typeof ResizeObserver;
});
beforeEach(() => {
  calls = [];
  status = HOSTED;
  stored = list(["owner@example.org"]);
  putAnswer = null;
  setTransportForTests(async (url, init = {}) => {
    const method = init.method ?? "GET";
    const body = init.body ? JSON.parse(String(init.body)) : undefined;
    calls.push({ method, url: String(url), body });
    if (url === "/api/account/key" && method === "GET") return json(status);
    if (url === "/api/account/key/reminders" && method === "GET") return json(stored);
    if (url === "/api/account/key/reminders" && method === "PUT") {
      if (putAnswer) return putAnswer();
      stored = list(body.addresses, { email_configured: stored.email_configured });
      return json(stored);
    }
    if (url === "/api/account") return json({ user_number: 1, role: "owner", pending_expires_at: null });
    if (url === "/api/account/team") return json({ members: [] });
    return problem(404, "not_found");
  });
});
afterEach(() => {
  cleanup();
  setTransportForTests(null);
  vi.unstubAllGlobals();
});

function show(role: Role = "owner") {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <AccountSettings role={role} />
    </QueryClientProvider>,
  );
}
const puts = () => calls.filter((c) => c.method === "PUT");

describe("the reminder address list", () => {
  it("lists the addresses and says when the reminders go", async () => {
    stored = list(["owner@example.org", "client@example.org"]);
    show();
    const items = within(await screen.findByRole("list", { name: "Reminder addresses" })).getAllByRole("listitem");
    expect(items.map((i) => i.textContent)).toEqual(["owner@example.orgRemove", "client@example.orgRemove"]);
    expect(screen.getByText(/30, 7 and 2 days before the key is due/)).toBeTruthy();
  });

  it("adds an address with a PUT of the whole list, in the body and not the URL", async () => {
    show();
    await screen.findByRole("list", { name: "Reminder addresses" });
    fireEvent.change(screen.getByLabelText("Add an address"), { target: { value: " Client@Example.org " } });
    fireEvent.click(screen.getByRole("button", { name: "Add" }));
    await waitFor(() => expect(puts()).toHaveLength(1));
    expect(puts()[0]).toEqual({
      method: "PUT",
      url: "/api/account/key/reminders",
      body: { addresses: ["owner@example.org", "Client@Example.org"] },
    });
    await screen.findByText("Client@Example.org");
    expect((screen.getByLabelText("Add an address") as HTMLInputElement).value).toBe("");
    for (const call of calls) expect(call.url).not.toContain("example.org");
  });

  it("removes an address", async () => {
    stored = list(["owner@example.org", "client@example.org"]);
    show();
    fireEvent.click(await screen.findByRole("button", { name: "Remove client@example.org" }));
    await waitFor(() => expect(puts()).toHaveLength(1));
    expect(puts()[0]?.body).toEqual({ addresses: ["owner@example.org"] });
    await waitFor(() => expect(screen.queryByText("client@example.org")).toBeNull());
  });

  it("removing the last address says no reminder email is sent", async () => {
    show();
    fireEvent.click(await screen.findByRole("button", { name: "Remove owner@example.org" }));
    expect(await screen.findByText(/No address yet: no reminder email is sent/)).toBeTruthy();
  });

  it("does not send an address that is already on the list", async () => {
    show();
    await screen.findByRole("list", { name: "Reminder addresses" });
    fireEvent.change(screen.getByLabelText("Add an address"), { target: { value: "OWNER@example.org" } });
    fireEvent.click(screen.getByRole("button", { name: "Add" }));
    expect(puts()).toHaveLength(0);
    expect((screen.getByLabelText("Add an address") as HTMLInputElement).value).toBe("");
  });

  it("stops at five: the field and Add are off and the list says so", async () => {
    stored = list(["a@example.org", "b@example.org", "c@example.org", "d@example.org", "e@example.org"]);
    show();
    await screen.findByText("e@example.org");
    expect((screen.getByLabelText("Add an address") as HTMLInputElement).disabled).toBe(true);
    expect((screen.getByRole("button", { name: "Add" }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByText(/The list is full/)).toBeTruthy();
  });

  it("says one plain sentence for a refused address and keeps the list", async () => {
    putAnswer = () => problem(400, "invalid_address");
    show();
    await screen.findByRole("list", { name: "Reminder addresses" });
    fireEvent.change(screen.getByLabelText("Add an address"), { target: { value: "who@example.org" } });
    fireEvent.click(screen.getByRole("button", { name: "Add" }));
    expect((await screen.findByRole("alert")).textContent).toBe(
      "That is not a valid email address. Nothing was saved.",
    );
    expect(document.body.textContent).not.toContain("server detail text");
    expect(screen.getByText("owner@example.org")).toBeTruthy();
  });

  it("has a sentence for each refusal and never the server's detail", () => {
    const err = (status: number, code: string) => new ApiError({ type: "x", title: "t", status, code });
    expect(failureText(err(400, "too_many_addresses"))).toBe(
      "At most 5 addresses can get the reminders. Remove one first.",
    );
    expect(failureText(err(409, "not_hosted"))).toBe("Reminder emails are for the hosted service only.");
  });

  it("shows a hostile address as plain text", async () => {
    stored = list([HOSTILE]);
    show();
    expect(await screen.findByText(HOSTILE)).toBeTruthy();
    expect(document.querySelector("img")).toBeNull();
  });

  it("says when the server has no mail set up, and the banner still shows", async () => {
    stored = list(["owner@example.org"], { email_configured: false });
    status = { ...HOSTED, banner: "due_7", days_left: 7 };
    show();
    expect(await screen.findByText(/Email is not set up on the server yet/)).toBeTruthy();
    expect(screen.getAllByRole("status").some((n) => /is due for rotation in 7 days/.test(n.textContent ?? ""))).toBe(
      true,
    );
  });
});

describe("where the list does not show", () => {
  it("is absent for a key that is not hosted, and never asked for", async () => {
    status = { ...HOSTED, hosted: undefined, source: "file", days_left: undefined };
    show();
    await screen.findByText("the key file FinHive made");
    expect(screen.queryByTestId("key-reminders")).toBeNull();
    expect(calls.some((c) => c.url === "/api/account/key/reminders")).toBe(false);
  });

  it("is absent when the server says there is no list", async () => {
    stored = list([], { available: false });
    show();
    await waitFor(() => expect(calls.some((c) => c.url === "/api/account/key/reminders")).toBe(true));
    await new Promise((r) => setTimeout(r, 20));
    expect(screen.queryByTestId("key-reminders")).toBeNull();
  });

  it.each(["bookkeeper", "viewer"] as Role[])("a %s never sees or asks for it", async (role) => {
    show(role);
    await screen.findByText(/You are user/);
    expect(screen.queryByTestId("key-reminders")).toBeNull();
    expect(calls.some((c) => c.url.startsWith("/api/account/key"))).toBe(false);
  });
});
