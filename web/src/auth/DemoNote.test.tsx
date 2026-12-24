// @vitest-environment jsdom
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { DemoNote } from "./DemoNote";

const asked = vi.fn();
function answer(body: object) {
  vi.stubGlobal(
    "fetch",
    asked.mockImplementation(async () => new Response(JSON.stringify(body), { status: 200 })),
  );
}
afterEach(() => {
  cleanup();
  asked.mockReset();
  vi.unstubAllGlobals();
});

it("says on the online demo that the data is made up", async () => {
  answer({ needed: false, demo: true });
  render(<DemoNote />);
  expect(await screen.findByText(/made-up data/)).toBeTruthy();
});

it.each([{ needed: false }, { needed: false, no_sign_in: true, demo: true }])("says nothing for %o", async (body) => {
  answer(body);
  render(<DemoNote />);
  await waitFor(() => expect(asked).toHaveBeenCalled());
  await new Promise((done) => setTimeout(done, 20));
  expect(screen.queryByText(/made-up data/)).toBeNull();
});
