// The preferences a person saves (GET and PUT /api/me/preferences): the theme, plus a colour for
// each security status. This file turns them into CSS variables on <html>, so the grid's status
// cells change at once (they read the same variables as the rest of the app).
import { SECURITY_STATUSES, type SecurityStatus, type StatusColour, type StatusColours } from "@/api/types";

/** The text sizes, as a share of the normal size. */
export const TEXT_SIZES = {
  small: { label: "Small", scale: 0.9 },
  normal: { label: "Normal", scale: 1 },
  large: { label: "Large", scale: 1.2 },
  largest: { label: "Largest", scale: 1.4 },
} as const;
export type TextSize = keyof typeof TEXT_SIZES;
export const scaleOf = (size: TextSize | null | undefined): number => TEXT_SIZES[size ?? "normal"].scale;

/** The two sizes as CSS variables: index.css works every tab's text out from them. */
export function applyTextSizes(
  sizes: { value_size?: TextSize | null; heading_size?: TextSize | null },
  root: HTMLElement = document.documentElement,
): void {
  root.style.setProperty("--value-scale", String(scaleOf(sizes.value_size)));
  root.style.setProperty("--heading-scale", String(scaleOf(sizes.heading_size)));
}

export type ColourDraft = Record<SecurityStatus, StatusColour>;

const WEIGHT_BOLD = "600";
const WEIGHT_REGULAR = "400";

const varNames = (status: SecurityStatus) => {
  const key = status.toLowerCase();
  return { bg: `--status-${key}-bg`, fg: `--status-${key}-fg`, weight: `--status-${key}-weight` };
};

/** The CSS variables a set of saved colours overrides. A status with no colour clears its own. */
export function statusVars(colours: StatusColours): Record<string, string | null> {
  const vars: Record<string, string | null> = {};
  for (const status of SECURITY_STATUSES) {
    const names = varNames(status);
    const colour = colours[status];
    vars[names.bg] = colour?.background ?? null;
    vars[names.fg] = colour?.text ?? null;
    vars[names.weight] = colour ? (colour.bold === false ? WEIGHT_REGULAR : WEIGHT_BOLD) : null;
  }
  return vars;
}

export function applyStatusColours(colours: StatusColours, root: HTMLElement = document.documentElement): void {
  for (const [name, value] of Object.entries(statusVars(colours))) {
    if (value === null) root.style.removeProperty(name);
    else root.style.setProperty(name, value);
  }
}

export function applyTheme(theme: "light" | "dark" | null, root: HTMLElement = document.documentElement): void {
  if (theme === null) delete root.dataset.theme;
  else root.dataset.theme = theme;
}

/** What the tokens currently resolve to, with any saved override taken off for the moment of reading. */
export function readTokenColours(root: HTMLElement = document.documentElement): ColourDraft {
  const kept: [string, string][] = [];
  for (const status of SECURITY_STATUSES) {
    for (const name of Object.values(varNames(status))) {
      const value = root.style.getPropertyValue(name);
      if (value) kept.push([name, value]);
      root.style.removeProperty(name);
    }
  }
  const style = getComputedStyle(root);
  const draft = Object.fromEntries(
    SECURITY_STATUSES.map((status) => {
      const names = varNames(status);
      return [
        status,
        {
          background: style.getPropertyValue(names.bg).trim(),
          text: style.getPropertyValue(names.fg).trim(),
          bold: true,
        },
      ];
    }),
  ) as ColourDraft;
  for (const [name, value] of kept) root.style.setProperty(name, value);
  return draft;
}

/** Only the statuses the person changed are saved; an untouched status keeps following the theme. */
export function changedColours(draft: ColourDraft, defaults: ColourDraft): StatusColours {
  const out: StatusColours = {};
  for (const status of SECURITY_STATUSES) {
    const d = draft[status];
    const base = defaults[status];
    if (d.background !== base.background || d.text !== base.text || d.bold !== base.bold) out[status] = d;
  }
  return out;
}

/** A draft from saved colours, filled with defaults for the statuses that have none. */
export function draftFrom(saved: StatusColours | undefined, defaults: ColourDraft): ColourDraft {
  return Object.fromEntries(
    SECURITY_STATUSES.map((status) => [status, { ...defaults[status], ...(saved?.[status] ?? {}) }]),
  ) as ColourDraft;
}
