// The desktop's column-filter rules (src/Loan Manager/docs/filter_architecture.md), kept in the
// browser (decision Q29): a checkbox list of exact values, never a substring match, so "bg1" never
// matches "bg13"; date columns filter by month, grouped by year.

/** null means "no filter": every row passes. An empty list means "nothing selected": none pass. */
export type ExactFilterModel = string[] | null;

export type FilterKind = "exact" | "month";

/** The key a cell is filtered on: its exact text, or its YYYY-MM for a date column. */
export function filterKey(value: unknown, kind: FilterKind): string {
  if (value == null || value === "") return "";
  const text = String(value);
  return kind === "month" ? text.slice(0, 7) : text;
}

export function passesExactFilter(model: ExactFilterModel, value: unknown, kind: FilterKind): boolean {
  if (model == null) return true;
  return model.includes(filterKey(value, kind));
}

/** Distinct keys, sorted; blanks last, shown as "(Blank)". */
export function distinctKeys(values: Iterable<unknown>, kind: FilterKind): string[] {
  const keys = new Set<string>();
  for (const value of values) keys.add(filterKey(value, kind));
  return [...keys].sort((a, b) => (a === "" ? 1 : b === "" ? -1 : a.localeCompare(b, "en", { numeric: true })));
}

/** Month keys grouped by year, for the year-then-month tree. */
export function monthsByYear(keys: string[]): Map<string, string[]> {
  const years = new Map<string, string[]>();
  for (const key of keys) {
    const year = key === "" ? "" : key.slice(0, 4);
    years.set(year, [...(years.get(year) ?? []), key]);
  }
  return years;
}
