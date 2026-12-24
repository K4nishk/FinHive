// The two lists of the ledger (Q209). One grid, one set of hooks and one set of API calls serve
// both; this is everything that differs between them. A deposit is not
// deleted in bulk, so its screen shows no control for that. Both lists tick rows for a report.

export interface Ledger {
  list: "securities" | "deposits";
  base: "/api/securities" | "/api/deposits";
  /** What one row is called on screen. */
  noun: string;
  nouns: string;
  Noun: string;
  /** Deleting several rows at once, which goes to approval. */
  bulkDelete: boolean;
  /** The mark on a row that has a twin in the other list, and the column it sits in. */
  twinLabel: string;
}

export const SECURITIES: Ledger = {
  list: "securities",
  base: "/api/securities",
  noun: "security",
  nouns: "securities",
  Noun: "Security",
  bulkDelete: true,
  twinLabel: "Also in Deposits",
};

export const DEPOSITS: Ledger = {
  list: "deposits",
  base: "/api/deposits",
  noun: "deposit",
  nouns: "deposits",
  Noun: "Deposit",
  bulkDelete: false,
  twinLabel: "Also in Securities",
};

export const ledgerOf = (list: Ledger["list"]): Ledger => (list === "deposits" ? DEPOSITS : SECURITIES);

/** "1 deposit", "3 securities". */
export const countOf = (n: number, list: Ledger["list"]): string =>
  `${n} ${n === 1 ? ledgerOf(list).noun : ledgerOf(list).nouns}`;

/** Why a ticked row is left out of Extend and Delete: its report has to be decided first. */
export const waitingText = (n: number, ledger: Ledger): string =>
  `${n} ticked ${n === 1 ? `${ledger.noun} waits` : `${ledger.nouns} wait`} for approval. Approve or reject that report first, then ${ledger.bulkDelete ? "extend or delete" : "extend"}.`;

/** The rows a person ticked on a list, to make a report from. */
export interface PickedRows {
  list: Ledger["list"];
  ids: string[];
}
