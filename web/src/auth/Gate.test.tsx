// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Gate } from "./Gate";
import { resetSessionForTests } from "./session";

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

let calls: { url: string; body: unknown }[];
let signInAnswer: () => Response;
let meAnswer: () => Response;

beforeEach(() => {
  calls = [];
  signInAnswer = () => json({ access_token: "tok", expires_in: 3600, token_type: "bearer" });
  meAnswer = () => json({ role: "viewer" });
  vi.stubGlobal("fetch", async (url: string, init: RequestInit = {}) => {
    calls.push({ url, body: init.body ? JSON.parse(String(init.body)) : undefined });
    if (url === "/api/auth/refresh") return json({ code: "invalid_token" }, 401);
    if (url === "/api/auth/token") return signInAnswer();
    if (url === "/api/me") return meAnswer();
    return json({}, 404);
  });
  resetSessionForTests();
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("the gate in front of the app", () => {
  it("shows the app straight away on the stand-in server, with no sign-in", () => {
    render(
      <Gate mock>
        <p>the app</p>
      </Gate>,
    );
    expect(screen.getByText("the app")).toBeTruthy();
    expect(calls).toEqual([]);
  });

  it("holds the app back, signs in silently, and falls back to the sign-in form", async () => {
    render(
      <Gate mock={false}>
        <p>the app</p>
      </Gate>,
    );
    expect(screen.queryByText("the app")).toBeNull();
    expect(await screen.findByRole("button", { name: "Sign in" })).toBeTruthy();
    expect(calls.map((c) => c.url)).toEqual(["/api/auth/refresh", "/api/auth/setup"]);
  });

  it("signs in with the typed email and password, clears the password, and opens the app", async () => {
    render(
      <Gate mock={false}>
        <p>the app</p>
      </Gate>,
    );
    fireEvent.change(await screen.findByLabelText("Email"), { target: { value: "  viewer@finhive.local " } });
    const password = screen.getByLabelText("Password") as HTMLInputElement;
    fireEvent.change(password, { target: { value: "s3cret-pass" } });
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
    });

    expect(await screen.findByText("the app")).toBeTruthy();
    expect(calls.find((c) => c.url === "/api/auth/token")?.body).toEqual({
      email: "viewer@finhive.local",
      password: "s3cret-pass",
    });
  });

  it("shows only the change screen for a temporary password, never the app (Q226)", async () => {
    meAnswer = () => json({ role: "viewer", must_change: true });
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <Gate mock={false}>
          <p>the app</p>
        </Gate>
      </QueryClientProvider>,
    );
    fireEvent.change(await screen.findByLabelText("Email"), { target: { value: "new@finhive.local" } });
    fireEvent.change(screen.getByLabelText("Password"), { target: { value: "temporary-pass-1" } });
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
    });

    expect(await screen.findByRole("heading", { name: "Choose a new password" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Sign out" })).toBeTruthy();
    expect(screen.queryByText("the app")).toBeNull();
  });

  it("shows one message for a refusal, keeps the form, and empties the password", async () => {
    signInAnswer = () => json({ code: "invalid_credentials" }, 401);
    render(
      <Gate mock={false}>
        <p>the app</p>
      </Gate>,
    );
    fireEvent.change(await screen.findByLabelText("Email"), { target: { value: "owner@finhive.local" } });
    const password = screen.getByLabelText("Password") as HTMLInputElement;
    fireEvent.change(password, { target: { value: "wrong-pass" } });
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
    });

    await waitFor(() => expect(screen.getByRole("alert").textContent).toBe("Email or password is wrong."));
    expect(screen.queryByText("the app")).toBeNull();
    expect(password.value).toBe("");
    expect(document.body.textContent).not.toContain("wrong-pass");
  });
});

describe("a server that cannot be reached", () => {
  it("does not show the sign-in form: it says to try again, and the retry signs in", async () => {
    let up = false;
    meAnswer = () => json({ role: "viewer" });
    vi.stubGlobal("fetch", async (url: string) => {
      if (!up) throw new TypeError("network down");
      if (url === "/api/auth/refresh") return json({ access_token: "tok", expires_in: 3600, token_type: "bearer" });
      if (url === "/api/me") return json({ role: "bookkeeper" });
      return json({}, 404);
    });
    resetSessionForTests();
    render(
      <Gate mock={false}>
        <p>the app</p>
      </Gate>,
    );

    expect((await screen.findByRole("alert")).textContent).toContain("Try again");
    expect(screen.queryByRole("button", { name: "Sign in" })).toBeNull();
    expect(screen.queryByText("the app")).toBeNull();

    up = true;
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText("the app")).toBeTruthy();
  });
});
