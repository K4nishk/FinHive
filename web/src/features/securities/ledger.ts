// The two lists of the ledger (Q209). One grid, one set of hooks and one set of API calls serve
// both; this is everything that differs between them. The Deposits list has no approvals, paid
// off or bulk actions yet, so its screen shows no control for them.

export interface Ledger {
  list: "securities" | "deposits";
  base: "/api/securities" | "/api/deposits";
  /** What one row is called on screen. */
  noun: string;
  nouns: string;
  Noun: string;
  /** Paid off, bulk extend and delete, and the approval column. */
  approvals: boolean;
  /** The mark on a row that has a twin in the other list, and the column it sits in. */
  twinLabel: string;
}

export const SECURITIES: Ledger = {
  list: "securities",
  base: "/api/securities",
  noun: "security",
  nouns: "securities",
  Noun: "Security",
  approvals: true,
  twinLabel: "Also in Deposits",
};

export const DEPOSITS: Ledger = {
  list: "deposits",
  base: "/api/deposits",
  noun: "deposit",
  nouns: "deposits",
  Noun: "Deposit",
  approvals: false,
  twinLabel: "Also in Securities",
};
