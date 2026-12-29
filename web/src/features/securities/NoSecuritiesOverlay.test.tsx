// @vitest-environment jsdom
// The grid's empty state is a component, not an HTML string (review N2 of lane W-SEC).
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import { NoSecuritiesOverlay } from "./SpreadsheetTab";

afterEach(cleanup);

it("says that no security matches, as text in AG Grid's own overlay class", () => {
  render(<NoSecuritiesOverlay />);
  const text = screen.getByText("No securities match these filters.");
  expect(text.className).toBe("ag-overlay-no-rows-center");
});
