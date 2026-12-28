// @vitest-environment jsdom
// Trial finding: at phone width "Sign out" was pushed off the screen. Below `sm` the words give way.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { SessionMenu } from "./SessionMenu";

afterEach(cleanup);

describe("the signed-in corner of the header", () => {
  it("keeps Sign out and a named account button, and drops the words on a phone", () => {
    const onAccount = vi.fn();
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <SessionMenu role="bookkeeper" onAccount={onAccount} />
      </QueryClientProvider>,
    );
    expect(screen.getByTestId("signed-in-role").className).toContain("hidden sm:inline");
    const account = screen.getByRole("button", { name: "Account settings" });
    expect(account.querySelector("span")!.className).toContain("hidden sm:inline");
    fireEvent.click(account);
    expect(onAccount).toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Sign out" })).toBeTruthy();
  });
});
