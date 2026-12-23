// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Gate } from "./Gate";
import { resetSessionForTests } from "./session";

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

type Call = { url: string; method: string; headers: Record<string, string>; body: unknown };
let calls: Call[];
let needed: boolean;
let createAnswer: () => Response;

beforeEach(() => {
  calls = [];
  needed = true;
  createAnswer = () => new Response(null, { status: 204 });
  vi.stubGlobal("fetch", async (url: string, init: RequestInit = {}) => {
    const method = init.method ?? "GET";
    calls.push({
      url,
      method,
      headers: (init.headers ?? {}) as Record<string, string>,
      body: init.body ? JSON.parse(String(init.body)) : undefined,
    });
    if (url === "/api/auth/refresh") return json({ code: "invalid_token" }, 401);
    if (url === "/api/auth/setup" && method === "GET") return json({ needed });
    if (url === "/api/auth/setup") return createAnswer();
    if (url === "/api/auth/token") return json({ access_token: "tok", expires_in: 3600, token_type: "bearer" });
    if (url === "/api/me") return json({ role: "owner" });
    return json({}, 404);
  });
  resetSessionForTests();
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const open = () =>
  render(
    <Gate mock={false}>
      <p>the app</p>
    </Gate>,
  );

async function fill(email: string, password: string, again = password) {
  fireEvent.change(await screen.findByLabelText("Email"), { target: { value: email } });
  fireEvent.change(screen.getByLabelText("Password, at least 12 characters"), { target: { value: password } });
  fireEvent.change(screen.getByLabelText("The same password again"), { target: { value: again } });
}

const submit = () =>
  act(async () => {
    fireEvent.click(screen.getByRole("button", { name: "Continue" }));
  });

const creates = () => calls.filter((c) => c.url === "/api/auth/setup" && c.method === "POST");

describe("the first start: no account exists yet", () => {
  it("shows Create the owner's account instead of the sign-in form", async () => {
    open();

    expect(await screen.findByRole("heading", { name: "Create the owner's account" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Sign in" })).toBeNull();
    expect(screen.queryByText("the app")).toBeNull();
  });

  it("creates the owner with the session header, signs in and opens the app", async () => {
    open();
    await fill("  owner@example.com ", "a-long-password-1");
    await submit();

    expect(await screen.findByText("the app")).toBeTruthy();
    expect(creates()).toHaveLength(1);
    expect(creates()[0]?.body).toEqual({ email: "owner@example.com", password: "a-long-password-1" });
    expect(creates()[0]?.headers["X-FinHive-Session"]).toBe("cookie");
    expect(calls.find((c) => c.url === "/api/auth/token")?.body).toEqual({
      email: "owner@example.com",
      password: "a-long-password-1",
    });
  });

  it("sends nothing for a short password, and says why", async () => {
    open();
    await fill("owner@example.com", "short");
    await submit();

    expect(screen.getByRole("alert").textContent).toBe("Use at least 12 characters.");
    expect(creates()).toEqual([]);
  });

  it("sends nothing when the two passwords differ", async () => {
    open();
    await fill("owner@example.com", "a-long-password-1", "a-long-password-2");
    await submit();

    expect(screen.getByRole("alert").textContent).toBe("The two passwords are not the same.");
    expect(creates()).toEqual([]);
  });

  it("goes to sign-in when an account was made in the meantime", async () => {
    createAnswer = () => json({ code: "owner_exists" }, 409);
    open();
    await fill("owner@example.com", "a-long-password-1");
    await submit();

    expect(await screen.findByRole("button", { name: "Sign in" })).toBeTruthy();
    expect(screen.getByRole("alert").textContent).toBe("An account already exists. Sign in.");
    expect(document.body.textContent).not.toContain("a-long-password-1");
  });

  it("keeps the form when the server refuses or cannot be reached", async () => {
    createAnswer = () => json({ code: "internal_error" }, 500);
    open();
    await fill("owner@example.com", "a-long-password-1");
    await submit();

    expect(screen.getByRole("alert").textContent).toBe("The account was not made. Try again.");
    expect(screen.getByRole("button", { name: "Continue" })).toBeTruthy();
  });

  it("shows the sign-in form when setup is not needed", async () => {
    needed = false;
    open();

    expect(await screen.findByRole("button", { name: "Sign in" })).toBeTruthy();
    expect(screen.queryByRole("heading", { name: "Create the owner's account" })).toBeNull();
  });
});
