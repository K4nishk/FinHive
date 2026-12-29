// One definition of the interest report's layout, used by the on-screen table (ReportTable) and the print
// sheet (ReportPrintPage), so the two cannot drift (Q191): the nine columns with their labels and order,
// the column widths, the borrower heading's style, the Total and Grand Total labels and the total row.
import type { ReactNode } from "react";
import type { ReportList } from "@/api/types";
import { balanceOf, showMoney, showRupees, type Totals } from "@/lib/money";

/** The units a period is chosen in. */
export const UNITS = [
  ["months", "Months"],
  ["days", "Days"],
] as const;

export type ReportColumnKey =
  | "amount"
  | "depositor"
  | "date"
  | "due"
  | "period"
  | "newDue"
  | "interest"
  | "tds"
  | "cheque"
  | "commission"
  | "balance";

export interface ReportColumn {
  key: ReportColumnKey;
  /** The client's label, exactly as written (Q191). */
  label: string;
  /** Numbers stay on one line and sit right-aligned; text cells wrap inside their cell. */
  numeric: boolean;
  /**
   * Width on a fixed-layout table. A money column is `calc(<n>ch + padding)`: Amount is wide enough for a
   * crore-sized total on one line (12,34,56,789.00), the other four for 99,99,999.99. A text column
   * is `auto` (the Depositor): it takes what the other columns leave, and its words wrap (STACK-FIX 7, Q196).
   */
  width: string;
}

/**
 * `ch` is one digit's width. 12,34,56,789.00 is 11 digits and 4 separators, about 13; one more half-digit of
 * room makes 13.5. The padding is in px (4 px each side) so the A4 arithmetic in reportLayout.test is exact.
 */
const MONEY_WIDTH = "calc(13.5ch + 8px)";
/**
 * Interest, TDS, CHQ and Commission are a few per cent of the Amount: 99,99,999.99 is 9 digits and 3
 * separators, 10.5 `ch`; 11 leaves room. Sizing all five for a crore left the Depositor about 30 px on the
 * print page, one letter per line (demo 4, owner 2026-12-18).
 */
const SHARE_WIDTH = "calc(11ch + 8px)";
/** A date such as 31/12/2026 is 8 digits and 2 slashes, about 9 `ch`; 9.5 leaves room. */
const DATE_WIDTH = "calc(9.5ch + 8px)";
/** `999M`, or `Same day` wrapped on two lines. */
const PERIOD_WIDTH = "calc(6ch + 8px)";

export const REPORT_COLUMNS: readonly ReportColumn[] = [
  { key: "amount", label: "Amount", numeric: true, width: MONEY_WIDTH },
  { key: "depositor", label: "Depositor", numeric: false, width: "auto" },
  { key: "date", label: "Date", numeric: false, width: DATE_WIDTH },
  { key: "period", label: "Period", numeric: false, width: PERIOD_WIDTH },
  { key: "newDue", label: "New_Due", numeric: false, width: DATE_WIDTH },
  { key: "interest", label: "Interest", numeric: true, width: SHARE_WIDTH },
  { key: "tds", label: "TDS", numeric: true, width: SHARE_WIDTH },
  { key: "cheque", label: "CHQ", numeric: true, width: SHARE_WIDTH },
  { key: "commission", label: "Commission", numeric: true, width: SHARE_WIDTH },
];

/** A deposit's figures are whole rupees, 99,99,999: 7 digits and 2 separators, so 10 `ch` leaves room. */
const RUPEES_WIDTH = "calc(10ch + 8px)";

/**
 * A deposits report (the owner's rule of 2026-12-23): an interest report moves no date, so it shows the Due date the
 * deposit has, and it ends with the Balance (Interest - Commission).
 */
export const DEPOSIT_COLUMNS: readonly ReportColumn[] = [
  { key: "amount", label: "Amount", numeric: true, width: MONEY_WIDTH },
  { key: "depositor", label: "Depositor", numeric: false, width: "auto" },
  { key: "due", label: "Due", numeric: false, width: DATE_WIDTH },
  { key: "period", label: "Period", numeric: false, width: PERIOD_WIDTH },
  { key: "interest", label: "Interest", numeric: true, width: RUPEES_WIDTH },
  { key: "tds", label: "TDS", numeric: true, width: RUPEES_WIDTH },
  { key: "cheque", label: "CHQ", numeric: true, width: RUPEES_WIDTH },
  { key: "commission", label: "Commission", numeric: true, width: SHARE_WIDTH },
  { key: "balance", label: "Balance", numeric: true, width: RUPEES_WIDTH },
];

/** A date column more on A4: the figures of whole rupees give up the room for it. */
const NARROW_RUPEES = "calc(8.5ch + 8px)";
const MOVING_WIDTHS: Partial<Record<ReportColumnKey, string>> = {
  amount: "calc(11ch + 8px)",
  interest: NARROW_RUPEES,
  tds: NARROW_RUPEES,
  cheque: NARROW_RUPEES,
  commission: RUPEES_WIDTH,
  balance: NARROW_RUPEES,
};
/** A deposits EXTENSION does move due dates (Q222): it shows the new one after the Period. */
const MOVING_DEPOSIT_COLUMNS: readonly ReportColumn[] = DEPOSIT_COLUMNS.flatMap((c) => {
  const column = { ...c, width: MOVING_WIDTHS[c.key] ?? c.width };
  return c.key === "period"
    ? [column, { key: "newDue", label: "New due date", numeric: false, width: DATE_WIDTH } as const]
    : [column];
});

/** Whether any row has a new date: the server's `moves_due_dates`, read from the rows themselves. */
export const movesDueDates = (records: readonly { post_extension_due_date?: string | null }[]): boolean =>
  records.some((r) => r.post_extension_due_date);

/** `balance: false` is the paper of a deposits report without its Balance column. */
export const columnsOf = (list: ReportList, moves = false, balance = true): readonly ReportColumn[] => {
  if (list !== "deposits") return REPORT_COLUMNS;
  const columns = moves ? MOVING_DEPOSIT_COLUMNS : DEPOSIT_COLUMNS;
  return balance ? columns : columns.filter((c) => c.key !== "balance");
};

/** A deposits figure is a whole rupee; a securities one keeps its paise. */
export const moneyOf = (list: ReportList) => (list === "deposits" ? showRupees : showMoney);

/** The figures of a total row, in column order from Interest on. */
export function totalFigures(list: ReportList, t: Totals, balance = true): string[] {
  const money = moneyOf(list);
  const figures = [t.interest, t.tds, t.cheque, t.commission].map(money);
  return list === "deposits" && balance ? [...figures, money(balanceOf(t.interest, t.commission))] : figures;
}

/** A date cell with no date (a Paid-off row has none: the security is closed) shows a dash, not a blank. */
export const dateOrDash = (formatted: string): string => (formatted === "" ? "-" : formatted);

export const REPORT_LABELS: string[] = REPORT_COLUMNS.map((c) => c.label);

export const TOTAL_LABEL = "Total";
export const GRAND_TOTAL_LABEL = "Grand Total";

/** Cell padding is tight; text wraps (words break rather than run off the margin); numbers never wrap. */
export const TEXT_CELL = "break-words px-1 py-0.5 align-top";
export const NUM_CELL = "whitespace-nowrap px-1 py-0.5 text-right align-top";
export const cellClass = (column: Pick<ReportColumn, "numeric">): string => (column.numeric ? NUM_CELL : TEXT_CELL);

/** The borrower heading (Q191): centred on a light highlight. The colours are theme tokens (index.css). */
export const BORROWER_HEADING_BOX = "bg-highlight text-highlight-foreground text-center px-1 py-1";
/** The name itself: capitals (by CSS, after React has escaped the text), bold, italic, underlined. */
export const BORROWER_NAME_STYLE = "font-bold italic underline uppercase";

/** The `<colgroup>` of a fixed-layout table, so every borrower's table lines up. */
export function ReportColGroup(props: { list: ReportList; moves?: boolean; balance?: boolean }) {
  return (
    <colgroup>
      {columnsOf(props.list, props.moves, props.balance).map((c) => (
        <col key={c.key} style={{ width: c.width }} />
      ))}
    </colgroup>
  );
}

/**
 * A total row: the amount first, the label under Depositor, a blank span over the dates and period
 * (and over the Modify columns on screen), then the figures (`totalFigures`).
 */
export function TotalRow(props: {
  label: string;
  amount: ReactNode;
  figures: ReactNode[];
  /** How many columns lie between the label and Interest. */
  blank: number;
  testId: string;
  className: string;
}) {
  return (
    <tr className={`font-semibold ${props.className}`} data-testid={props.testId}>
      <td className={NUM_CELL}>{props.amount}</td>
      <td className={TEXT_CELL}>{props.label}</td>
      <td colSpan={props.blank} />
      {props.figures.map((figure, i) => (
        <td key={i} className={NUM_CELL}>
          {figure}
        </td>
      ))}
    </tr>
  );
}

/** The blank line before the Grand Total, so it stands apart from the last borrower's table. */
export function GrandTotalSpacer({ columns }: { columns: number }) {
  return (
    <tr aria-hidden="true" data-testid="grand-total-spacer" className="h-4">
      <td colSpan={columns} />
    </tr>
  );
}
