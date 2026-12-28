// The names and groups already in the ledger, for the suggestions of the New security and New deposit forms.
// They come from the rows the page has loaded; nothing is asked of the server for them and nothing is kept.
import type { Security } from "@/api/types";

export type Party = "borrower" | "depositor";

export interface Known {
  names: string[];
  groups: string[];
  /** The group on that person's latest row, by giving date; undefined for a name not seen before. */
  groupOf: (name: string) => string | undefined;
}

const keyOf = (name: string) => name.trim().replace(/\s+/g, " ").toLowerCase();

export function knownOf(rows: readonly Security[], party: Party): Known {
  const latest = new Map<string, { name: string; group: string; giving: string }>();
  const groups = new Map<string, string>();
  for (const row of rows) {
    const name = row[`${party}_name`];
    const group = row[`${party}_group`] ?? "";
    if (group.trim()) groups.set(keyOf(group), group);
    if (!name?.trim()) continue;
    const seen = latest.get(keyOf(name));
    if (!seen || row.giving_date > seen.giving) latest.set(keyOf(name), { name, group, giving: row.giving_date });
  }
  const sorted = (values: Iterable<string>) => [...values].sort((a, b) => a.localeCompare(b));
  return {
    names: sorted([...latest.values()].map((person) => person.name)),
    groups: sorted(groups.values()),
    groupOf: (name) => latest.get(keyOf(name))?.group,
  };
}
