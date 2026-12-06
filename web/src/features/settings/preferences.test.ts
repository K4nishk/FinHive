// @vitest-environment jsdom
import { afterEach, describe, expect, it } from "vitest";
import { applyStatusColours, applyTheme, changedColours, draftFrom, statusVars } from "./preferences";

afterEach(() => {
  document.documentElement.removeAttribute("style");
  delete document.documentElement.dataset.theme;
});

const defaults = Object.fromEntries(
  ["Active", "Overdue", "Pending", "Paidoff"].map((s) => [s, { background: "#111111", text: "#eeeeee", bold: true }]),
) as Parameters<typeof changedColours>[1];

describe("status colours reach the grid through CSS variables", () => {
  it("maps a saved colour to its three variables, and clears the statuses with none", () => {
    const vars = statusVars({ Overdue: { background: "#ff0000", text: "#ffffff", bold: false } });
    expect(vars["--status-overdue-bg"]).toBe("#ff0000");
    expect(vars["--status-overdue-fg"]).toBe("#ffffff");
    expect(vars["--status-overdue-weight"]).toBe("400");
    expect(vars["--status-active-bg"]).toBeNull();
  });

  it("applies at once on <html> and takes the override back off", () => {
    applyStatusColours({ Active: { background: "#00ff00", text: "#000000", bold: true } });
    expect(document.documentElement.style.getPropertyValue("--status-active-bg")).toBe("#00ff00");
    applyStatusColours({});
    expect(document.documentElement.style.getPropertyValue("--status-active-bg")).toBe("");
  });

  it("sets and clears the theme", () => {
    applyTheme("light");
    expect(document.documentElement.dataset.theme).toBe("light");
    applyTheme(null);
    expect(document.documentElement.dataset.theme).toBeUndefined();
  });

  it("saves only the statuses that differ from the theme's own colours", () => {
    const draft = draftFrom({ Pending: { background: "#123456", text: "#eeeeee", bold: true } }, defaults);
    expect(Object.keys(changedColours(draft, defaults))).toEqual(["Pending"]);
  });
});
