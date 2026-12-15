// @vitest-environment jsdom
// The grid's empty state is a component, not an HTML string (review N2 of lane W-SEC).
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import { NoLoansOverlay } from "./SpreadsheetTab";

afterEach(cleanup);

it("says that no loan matches, as text in AG Grid's own overlay class", () => {
  render(<NoLoansOverlay />);
  const text = screen.getByText("No loans match these filters.");
  expect(text.className).toBe("ag-overlay-no-rows-center");
});
