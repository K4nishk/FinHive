// The grid's columns at phone width. On a desktop the reference is pinned and the borrower's group, the depositor
// and its group stand before the amount; on a phone that leaves room for part of a name and nothing else. So there
// the same columns come in another order, narrower, and the reference scrolls with the rest.
import type { ColDef } from "ag-grid-community";
import { useCallback, useSyncExternalStore } from "react";
import type { Security } from "@/api/types";

/** Below Tailwind's md breakpoint, where the sidebar starts collapsed. index.css has the same number. */
const PHONE = "(max-width: 767.98px)";

/** What a person needs first, in order. In a 390 px window the first three fit beside the tick box and the row menu. */
const FIRST: Record<string, ColDef<Security>> = {
  borrower_name: { width: 73, minWidth: 73 }, // a longer name takes a second line (index.css)
  amount: { width: 96 }, // up to 9,99,99,999; a longer one ends in "…"
  due_date: { width: 85 },
  status: { width: 76 },
};

/** Under this a phone cannot hold the usual widths: a 360 px window cuts the due date. */
const NARROW_PHONE = "(max-width: 389.98px)";

/** The due date on two lines, "15/12" over "2026" (index.css), so it takes half the width. */
const TWO_LINE_DATE: ColDef<Security> = {
  cellClass: "due-two-lines",
  valueFormatter: (p) =>
    p.value ? new Date(`${p.value}T00:00:00`).toLocaleDateString("en-IN").replace(/\/(?=\d{4}$)/, "\n") : "",
};

export const PHONE_SELECTION: ColDef = { width: 26, minWidth: 26 };

/**
 * The desktop widths of the two columns whose desktop settings name none (these are AG Grid's own). The grid keeps
 * a width until it is told another, so they are set again when the window widens.
 */
export const DESKTOP_WIDTHS = [
  { key: "borrower_name", newWidth: 200 },
  { key: "ag-Grid-SelectionColumn", newWidth: 50 },
];

/** The grid in a 360 px window: less the collapsed sidebar, the page's padding and the grid's border. */
const NARROW_GRID = 360 - 56 - 16 - 2;

/**
 * The widths where the usual ones do not fit: a narrow phone, or larger text (`scale` above 1). The date takes a
 * second line under a shorter heading, and the name has what the rest leave of the narrowest phone.
 */
function tightWidths(scale: number): Record<string, ColDef<Security>> {
  const larger = (width: number) => Math.round(width * Math.max(1, scale));
  const amount = scale > 1 ? larger(90) : 96; // "9,99,99,999" in the larger text, with a little less to spare
  const date = scale > 1 ? larger(44) : 50;
  const name = NARROW_GRID - PHONE_SELECTION.width! - amount - date - (scale > 1 ? 0 : 36); // 36: the row menu
  return {
    borrower_name: { width: name, minWidth: name },
    amount: { width: amount },
    due_date: { width: date, headerName: "Due", ...TWO_LINE_DATE },
    status: { width: larger(76) },
  };
}

/**
 * `scale` is the larger of the person's two text sizes. With larger text the row menu scrolls with the rest, or
 * there is no room for the due date beside it.
 */
export function toPhoneColumns(defs: ColDef<Security>[], scale = 1, narrow = false): ColDef<Security>[] {
  const widths = narrow || scale > 1 ? tightWidths(scale) : FIRST;
  const first = Object.entries(widths).flatMap(([field, phone]) => {
    const def = defs.find((d) => d.field === field);
    return def ? [{ ...def, ...phone }] : [];
  });
  const rest = defs
    .filter((d) => !d.field || !(d.field in FIRST))
    .map((d) => {
      if (d.colId === "actions") return { ...d, width: 36, ...(scale > 1 ? { pinned: null } : {}) };
      const wider = scale > 1 ? { ...d, width: Math.round((d.width ?? 200) * scale) } : d;
      return d.pinned ? { ...wider, pinned: null } : wider; // null, because undefined leaves a column pinned
    });
  return [...first, ...rest];
}

function useMedia(text: string): boolean {
  const subscribe = useCallback(
    (onChange: () => void) => {
      if (typeof matchMedia !== "function") return () => undefined;
      const query = matchMedia(text);
      query.addEventListener("change", onChange);
      return () => query.removeEventListener("change", onChange);
    },
    [text],
  );
  return useSyncExternalStore(subscribe, () => typeof matchMedia === "function" && matchMedia(text).matches);
}

/** True at phone width; follows the window as it is resized or turned. */
export const usePhoneWidth = (): boolean => useMedia(PHONE);

/** True on a phone too narrow for the usual column widths. */
export const useNarrowPhone = (): boolean => useMedia(NARROW_PHONE);
