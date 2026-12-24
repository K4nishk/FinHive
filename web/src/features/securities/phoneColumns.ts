// The grid's columns at phone width. On a desktop the reference is pinned and the borrower's group, the depositor
// and its group stand before the amount; on a phone that leaves room for part of a name and nothing else. So there
// the same columns come in another order, narrower, and the reference scrolls with the rest.
import type { ColDef } from "ag-grid-community";
import { useSyncExternalStore } from "react";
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

export const PHONE_SELECTION: ColDef = { width: 26, minWidth: 26 };

/**
 * The desktop widths of the two columns whose desktop settings name none (these are AG Grid's own). The grid keeps
 * a width until it is told another, so they are set again when the window widens.
 */
export const DESKTOP_WIDTHS = [
  { key: "borrower_name", newWidth: 200 },
  { key: "ag-Grid-SelectionColumn", newWidth: 50 },
];

export function toPhoneColumns(defs: ColDef<Security>[]): ColDef<Security>[] {
  const first = Object.entries(FIRST).flatMap(([field, phone]) => {
    const def = defs.find((d) => d.field === field);
    return def ? [{ ...def, ...phone }] : [];
  });
  const rest = defs
    .filter((d) => !d.field || !(d.field in FIRST))
    .map((d) => {
      if (d.colId === "actions") return { ...d, width: 36 };
      return d.pinned ? { ...d, pinned: null } : d; // null, because undefined leaves a column pinned
    });
  return [...first, ...rest];
}

function subscribe(onChange: () => void) {
  if (typeof matchMedia !== "function") return () => undefined;
  const query = matchMedia(PHONE);
  query.addEventListener("change", onChange);
  return () => query.removeEventListener("change", onChange);
}

/** True at phone width; follows the window as it is resized or turned. */
export const usePhoneWidth = (): boolean =>
  useSyncExternalStore(subscribe, () => typeof matchMedia === "function" && matchMedia(PHONE).matches);
