// @vitest-environment jsdom
// Each person's text sizes (Account settings): shown at once, saved with nothing else changed, and
// put back when the save fails.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it } from "vitest";
import { setTransportForTests } from "@/api/client";
import { TextSize } from "./TextSize";
import { useApplySavedPreferences } from "./usePreferences";

let stored: Record<string, unknown>;
let puts: { body: unknown; ifMatch: string | null }[];
let fail: number | null;

beforeEach(() => {
  stored = { theme: "dark", status_colours: {}, row_version: 0 };
  puts = [];
  fail = null;
  setTransportForTests((async (_url: string, init: RequestInit) => {
    if (init.method === "PUT") {
      const body = JSON.parse(String(init.body)) as Record<string, unknown>;
      puts.push({ body, ifMatch: new Headers(init.headers).get("If-Match") });
      if (fail)
        return new Response(JSON.stringify({ code: "unavailable", title: "No", status: fail }), { status: fail });
      stored = { ...body, row_version: Number(stored.row_version) + 1 };
    }
    return new Response(JSON.stringify(stored), { status: 200 });
  }) as never);
});
afterEach(() => {
  cleanup();
  setTransportForTests(null);
  document.documentElement.removeAttribute("style");
  delete document.documentElement.dataset.theme;
});

function Page() {
  useApplySavedPreferences();
  return <TextSize />;
}
const show = () =>
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <Page />
    </QueryClientProvider>,
  );
const pick = async (group: string, size: string) =>
  fireEvent.click(within(await screen.findByRole("group", { name: group })).getByRole("button", { name: size }));
const css = (name: string) => document.documentElement.style.getPropertyValue(name);

it("changes values and headings apart, and saves them without choosing a theme", async () => {
  show();
  await pick("Size of values", "Largest");
  await waitFor(() => expect(css("--value-scale")).toBe("1.4"));
  expect(css("--heading-scale")).toBe("1");
  await waitFor(() => expect(stored.row_version).toBe(1));
  expect(puts[0]).toEqual({ body: { theme: null, status_colours: {}, value_size: "largest" }, ifMatch: '"v0"' });

  await waitFor(() =>
    expect(screen.getAllByRole("button", { name: "Largest" })[0]!.getAttribute("aria-pressed")).toBe("true"),
  );
  await pick("Size of headings", "Small");
  await waitFor(() => expect(stored).toMatchObject({ value_size: "largest", heading_size: "small", row_version: 2 }));
  expect(css("--heading-scale")).toBe("0.9");
  expect(document.documentElement.dataset.theme).toBeUndefined();
});

it("puts the old size back when it was not saved", async () => {
  fail = 503;
  show();
  await pick("Size of values", "Large");
  await waitFor(() => expect(puts).toHaveLength(1));
  await waitFor(() => expect(css("--value-scale")).toBe("1"));
});
