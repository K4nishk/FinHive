// One client route besides the shell: the print view of a report, at `/reports/<report id>/print`
// (Q36: the id, never a name, is all the path holds). No router library: the page listens for
// `popstate` and for its own `navigate`. The desktop's server answers any path without a dot with
// the single-page app, so a reload on this path still works. The one-file demo is opened from a folder,
// where a browser refuses a new path: there the route is behind the `#`.
import { useSyncExternalStore } from "react";

const CHANGED = "finhive-route";
const PRINT_PATH = /^\/reports\/(RPT_\d{8}_\d{1,6})\/print$/;

export const printPathOf = (reportId: string): string => `/reports/${encodeURIComponent(reportId)}/print`;

/** The report id in a print path, or null for any other path. */
export function printIdOf(path: string): string | null {
  return PRINT_PATH.exec(path)?.[1] ?? null;
}

export function navigate(path: string): void {
  if (__DEMO_FILE__) window.location.hash = path === "/" ? "" : path;
  else window.history.pushState(null, "", path);
  window.dispatchEvent(new Event(CHANGED));
}

/** Leaves the print view: back to where it was opened from, or to the shell when it was opened directly. */
export function leavePrint(): void {
  if (window.history.state === null && window.history.length > 1) window.history.back();
  else navigate("/");
}

function subscribe(listener: () => void): () => void {
  window.addEventListener("popstate", listener);
  window.addEventListener(CHANGED, listener);
  return () => {
    window.removeEventListener("popstate", listener);
    window.removeEventListener(CHANGED, listener);
  };
}

export function usePath(): string {
  return useSyncExternalStore(subscribe, () =>
    __DEMO_FILE__ ? window.location.hash.slice(1) || "/" : window.location.pathname,
  );
}
