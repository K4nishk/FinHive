// The Loans and Deposits tabs (`ledger`): an Excel-style grid over every row of one list, for the owner and the bookkeeper to edit
// and for a viewer to read. Decisions it carries (wave-2/DECISIONS_2026-12-02.md):
//   Q29 AG Grid Community; the desktop's exact and month filters; a "⋯" menu, not right-click.
//   Q30 every page through the cursor, then client-side sort and filter (to about 10,000 loans).
//   Q31 /api/loans/{reference_id} with If-Match.   Q32 only cell edits are optimistic.
//   Q33 deleting several loans is a proposal (202).   Q34 a viewer gets a read-only grid.
//   Q35 export comes from the server.   Q36 nothing persisted in the browser, no filter in the URL.
import {
  AllCommunityModule,
  ModuleRegistry,
  themeQuartz,
  type CellClassRules,
  type CellEditRequestEvent,
  type ColDef,
  type FilterChangedEvent,
  type GridApi,
  type GetRowIdParams,
  type RowClassRules,
  type RowHeightParams,
  type SelectionChangedEvent,
  type ValueFormatterParams,
  type ValueGetterParams,
} from "ag-grid-community";
import { AgGridReact } from "ag-grid-react";
import { CalendarPlus, Download, FlaskConical, Plus, Search, Trash2 } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { toast } from "sonner";
import { until, hold, useDemoTarget } from "@/demo/bus";
import { todayIso } from "@/lib/dates";
import { LOAN_STATUSES, type Loan, type LoanPatch, type LoanStatus } from "@/api/types";
import { can } from "@/auth/permissions";
import { useRole } from "@/auth/role";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { AMOUNT_PROBLEM, MAX_AMOUNT, wholeNumber } from "@/lib/money";
import { formatInr } from "@/lib/utils";
import { useAwaitingRefs } from "@/features/approvals/useApprovals";
import { ExtendDialog, loanIdsText, PaidOffDialog } from "./ActionDialogs";
import { DepositExtendDialog } from "./DepositExtendDialog";
import { ExactValueFilter } from "./ExactValueFilter";
import { SECURITIES, type Ledger } from "./ledger";
import { NewLoanDialog } from "./NewLoanDialog";
import { ReferenceCell } from "./ReferenceCell";
import { RowActions, type LoanGridContext } from "./RowActions";
import { duplicateOf, useCellEdits, useLoanWrites, useLoans, useMatches } from "./useLoans";

ModuleRegistry.registerModules([AllCommunityModule]);

// The grid's own colours come from the same tokens as the rest of the app (no hex here).
const gridTheme = themeQuartz.withParams({
  backgroundColor: "var(--background)",
  foregroundColor: "var(--foreground)",
  borderColor: "var(--border)",
  accentColor: "var(--accent)",
  headerBackgroundColor: "var(--muted)",
  oddRowBackgroundColor: "var(--background)",
  spacing: 6,
  fontSize: 13,
});

const EDITABLE = new Set<keyof LoanPatch>([
  "borrower_name",
  "borrower_group",
  "depositor_name",
  "depositor_group",
  "amount",
  "status",
  "due_date", // only where it is empty (canEditCell): Q101's "set a due date first"
]);

/** A cell the grid lets a person edit. A due date can be SET where a loan has none, never changed. */
export function canEditCell(field: keyof LoanPatch | undefined, loan: Loan | undefined): boolean {
  if (!field || !EDITABLE.has(field)) return false;
  return field !== "due_date" || (loan !== undefined && !loan.due_date);
}

const statusClass: CellClassRules<Loan, LoanStatus> = {
  "status-active": (p) => p.value === "Active",
  "status-overdue": (p) => p.value === "Overdue",
  "status-pending": (p) => p.value === "Pending",
  "status-paidoff": (p) => p.value === "Paidoff",
};

const EMPTY: ReadonlySet<string> = new Set();
const MARKED_ROW_HEIGHT = 52;

const exactFilter = { filter: ExactValueFilter, filterParams: { kind: "exact" } };
const monthFilter = { filter: ExactValueFilter, filterParams: { kind: "month" } };
const dateText = (p: ValueFormatterParams<Loan, string | null>) =>
  p.value ? new Date(`${p.value}T00:00:00`).toLocaleDateString("en-IN") : "";

/** Turns what the editor produced into a typed change, or a reason to refuse it. */
export function toPatch(field: keyof LoanPatch, raw: unknown): LoanPatch | string {
  if (field === "amount") {
    // A number from the grid's editor, or text. An empty cell is not 0 (Number(null) and Number("") are).
    const amount =
      typeof raw === "number"
        ? Number.isInteger(raw) && raw >= 0 && raw <= MAX_AMOUNT
          ? raw
          : null
        : wholeNumber(String(raw ?? ""), 0, MAX_AMOUNT);
    return amount === null ? AMOUNT_PROBLEM : { amount };
  }
  if (field === "due_date") {
    return typeof raw === "string" && /^\d{4}-\d{2}-\d{2}$/.test(raw) ? { due_date: raw } : "Pick a due date.";
  }
  if (field === "status") {
    return LOAN_STATUSES.includes(raw as LoanStatus) ? { status: raw as LoanStatus } : "Pick a status from the list.";
  }
  const text = String(raw ?? "").trim();
  if (field === "depositor_group") return { depositor_group: text || null };
  return text ? { [field]: text } : "This field cannot be empty.";
}

/** Deselects every selected row that the current filters or quick search hide. Returns how many it dropped. */
export function dropHiddenSelection(api: GridApi<Loan>): number {
  const shown = new Set<string>();
  api.forEachNodeAfterFilter((node) => {
    if (node.id) shown.add(node.id);
  });
  const hidden = api.getSelectedNodes().filter((node) => node.id !== undefined && !shown.has(node.id));
  if (hidden.length > 0) api.setNodesSelected({ nodes: hidden, newValue: false });
  return hidden.length;
}

/** The grid's empty state, as a component: AG Grid's own empty-overlay option takes an HTML string, which the sink scan refuses. */
export function NoLoansOverlay({ nouns = "loans" }: { nouns?: string }) {
  return <span className="ag-overlay-no-rows-center">No {nouns} match these filters.</span>;
}

/** Ids compared by their numbers: a deposit id is not zero-padded (D2026_12_10 after D2026_12_2). */
export const byReference = (a: string, b: string) => a.localeCompare(b, "en", { numeric: true });

export function SpreadsheetTab({ onOpenExport, ledger = SECURITIES }: { onOpenExport: () => void; ledger?: Ledger }) {
  const { role } = useRole();
  const canWrite = can(role, "loan.write");
  const loansQuery = useLoans(ledger);
  const awaitingQuery = useAwaitingRefs();
  const awaitingApproval = (ledger.approvals ? awaitingQuery.data : undefined) ?? EMPTY;
  const matchesQuery = useMatches();
  const matched = ledger.list === "loans" ? matchesQuery.data?.securities : matchesQuery.data?.deposits;
  const twins = useMemo<ReadonlySet<string>>(() => new Set(matched ?? []), [matched]);
  const { editCell, saving } = useCellEdits(ledger);
  const { remove, create, bulkDelete, extend, extendNow, paidOff } = useLoanWrites(ledger);
  const gridRef = useRef<AgGridReact<Loan>>(null);

  const [quickFilter, setQuickFilter] = useState(""); // in state only, never in the URL (Q36)
  const [selected, setSelected] = useState<Loan[]>([]);
  const [shown, setShown] = useState<number | null>(null);
  const [newLoanOpen, setNewLoanOpen] = useState(false);
  const [extendLoans, setExtendLoans] = useState<Loan[]>([]);
  const [paidOffLoan, setPaidOffLoan] = useState<Loan | null>(null);
  const [confirm, setConfirm] = useState<{ loans: Loan[] } | null>(null);
  const [extendPreset, setExtendPreset] = useState<{ period: string } | undefined>(undefined);

  const [extendRow, setExtendRow] = useState<Loan | null>(null); // Deposits: one row, at once

  const askDelete = useCallback((loans: Loan[]) => setConfirm({ loans }), []);

  const context = useMemo<LoanGridContext>(
    () => ({
      canWrite,
      awaitingApproval,
      onDuplicate: (loan) => create.mutate(duplicateOf(loan)),
      onDelete: (loan) => askDelete([loan]),
      onExtend: (loan) => (ledger.approvals ? setExtendLoans([loan]) : setExtendRow(loan)),
      onPaidOff: ledger.approvals ? (loan) => setPaidOffLoan(loan) : undefined,
      noun: ledger.noun,
    }),
    [canWrite, awaitingApproval, create, askDelete, ledger],
  );

  const columnDefs = useMemo<ColDef<Loan>[]>(
    () => [
      {
        field: "reference_id",
        headerName: "Reference",
        pinned: "left",
        width: twins.size > 0 ? 160 : 130, // room for the mark under the id
        cellRenderer: ReferenceCell,
        cellRendererParams: { twins, twinLabel: ledger.twinLabel },
        comparator: byReference,
        ...exactFilter,
      },
      { field: "borrower_name", headerName: "Borrower", minWidth: 160, ...exactFilter },
      { field: "borrower_group", headerName: "Borrower group", width: 140, ...exactFilter },
      { field: "depositor_name", headerName: "Depositor", minWidth: 160, ...exactFilter },
      { field: "depositor_group", headerName: "Depositor group", width: 140, ...exactFilter },
      {
        field: "amount",
        headerName: "Amount",
        width: 140,
        type: "rightAligned",
        filter: "agNumberColumnFilter",
        cellEditor: "agNumberCellEditor",
        cellEditorParams: { min: 0, precision: 0 },
        valueFormatter: (p: ValueFormatterParams<Loan, number>) => formatInr(p.value),
      },
      { field: "giving_date", headerName: "Given on", width: 120, valueFormatter: dateText, ...monthFilter },
      { field: "due_period", headerName: "Months", width: 96, type: "rightAligned", ...exactFilter },
      {
        field: "due_date",
        headerName: "Due on",
        width: 120,
        valueFormatter: dateText,
        cellEditor: "agDateStringCellEditor",
        ...monthFilter,
      },
      {
        field: "status",
        headerName: "Status",
        width: 120,
        cellClassRules: statusClass,
        cellEditor: "agSelectCellEditor",
        // A list with no paid off does not offer it (the server refuses it by edit anyway).
        cellEditorParams: { values: LOAN_STATUSES.filter((s) => ledger.approvals || s !== "Paidoff") },
        ...exactFilter,
      },
      ...(ledger.approvals
        ? [
            {
              colId: "approval",
              headerName: "Approval",
              width: 150,
              sortable: false,
              filter: false,
              editable: false,
              valueGetter: (p: ValueGetterParams<Loan>) =>
                p.data && awaitingApproval.has(p.data.reference_id) ? "Awaiting approval" : "",
            },
          ]
        : []),
      ...(canWrite
        ? [
            {
              colId: "actions",
              headerName: "",
              width: 56,
              pinned: "right" as const,
              sortable: false,
              filter: false,
              cellRenderer: RowActions,
            },
          ]
        : []),
    ],
    [canWrite, awaitingApproval, ledger, twins],
  );

  const defaultColDef = useMemo<ColDef<Loan>>(
    () => ({
      sortable: true,
      resizable: true,
      editable: (p) => canWrite && canEditCell(p.colDef.field as keyof LoanPatch | undefined, p.data),
    }),
    [canWrite],
  );

  const rowClassRules = useMemo<RowClassRules<Loan>>(
    () => ({ "row-pending-approval": (p) => !!p.data && awaitingApproval.has(p.data.reference_id) }),
    [awaitingApproval],
  );

  // A marked row holds two lines, so only it is taller. The matches arrive after the rows do.
  const getRowHeight = useCallback(
    (p: RowHeightParams<Loan>) => (p.data && twins.has(p.data.reference_id) ? MARKED_ROW_HEIGHT : undefined),
    [twins],
  );
  useEffect(() => {
    const api = gridRef.current?.api;
    api?.resetRowHeights();
    api?.refreshCells({ columns: ["reference_id"], force: true });
  }, [twins]);

  // readOnlyEdit: the grid never changes its own rows. Every edit goes through the query cache,
  // so the screen and the server can only disagree for as long as a request is in flight.
  const onCellEditRequest = useCallback(
    (event: CellEditRequestEvent<Loan>) => {
      const field = event.colDef.field as keyof LoanPatch | undefined;
      if (!event.data || !field || !canEditCell(field, event.data) || event.newValue === event.oldValue) return;
      const patch = toPatch(field, event.newValue);
      if (typeof patch === "string") {
        toast.error(`${ledger.Noun} ${event.data.reference_id}: ${patch}`);
        return;
      }
      editCell(event.data, patch);
    },
    [editCell, ledger],
  );

  const onSelectionChanged = useCallback((event: SelectionChangedEvent<Loan>) => {
    setSelected(event.api.getSelectedRows());
  }, []);

  // A filter change must never leave a hidden row selected: a bulk action only touches rows in view (Q80).
  const onFilterChanged = useCallback((event: FilterChangedEvent<Loan>) => dropHiddenSelection(event.api), []);

  const getRowId = useCallback((p: GetRowIdParams<Loan>) => p.data.reference_id, []);

  async function confirmDelete(loans: Loan[]) {
    setConfirm(null);
    if (loans.length === 1) {
      remove.mutate(loans[0]!);
    } else {
      await bulkDelete.mutateAsync(loans).catch(() => undefined); // the mutation's toast has said why
    }
    gridRef.current?.api.deselectAll();
  }

  /** Plays a second user: bumps the first selected (or first shown) row on the server. */
  async function simulateOtherUser() {
    const api = gridRef.current?.api;
    const target = selected[0] ?? api?.getDisplayedRowAtIndex(0)?.data;
    if (!api || !target) return;
    const { simulateOtherEdit } = await import("@/api/mockServer"); // stand-in server only
    if (!simulateOtherEdit(target.reference_id)) return;
    toast.info(
      `Someone else just edited loan ${target.reference_id}. Edit any of its cells now to see the 409 roll back.`,
    );
    const node = api.getRowNode(target.reference_id);
    if (node) api.ensureNodeVisible(node, "middle");
    api.flashCells({ rowNodes: node ? [node] : [] });
  }

  // ---- The guided demo's commands. They go through the same paths a person's clicks do. --------
  const live = useRef({ loans: loansQuery.data ?? [], awaiting: awaitingApproval, saving });
  live.current = { loans: loansQuery.data ?? [], awaiting: awaitingApproval, saving };

  /** Loans the demo may act on: active, untouched since the seed, and not waiting on an approval. */
  const fresh = () =>
    live.current.loans.filter(
      (l) => l.status === "Active" && l.row_version === 1 && !live.current.awaiting.has(l.reference_id),
    );
  const gridApi = () => until(() => gridRef.current?.api, "The ledger");
  const reveal = async (loan: Loan) => {
    const api = await gridApi();
    const node = api.getRowNode(loan.reference_id);
    if (node) api.ensureNodeVisible(node, "middle");
    return node;
  };

  useDemoTarget(
    "loans",
    __API_MOCK__ && ledger.list === "loans"
      ? async (command, arg) => {
          const api = await gridApi();
          await until(() => live.current.loans.length > 0, "The loans");
          switch (command) {
            case "reset":
              setQuickFilter("");
              setExtendLoans([]);
              setPaidOffLoan(null);
              setConfirm(null);
              api.deselectAll();
              api.ensureIndexVisible(0, "top");
              return;
            case "scroll":
              api.ensureIndexVisible(250, "top");
              await hold(1000);
              api.ensureIndexVisible(0, "top");
              await hold(500);
              return;
            case "filter":
              setQuickFilter(String(arg ?? ""));
              await hold(600);
              return;
            case "edit": {
              const loan = fresh()[0];
              if (!loan) throw new Error("No untouched loan is left to edit. Reset the demo.");
              const node = await reveal(loan);
              editCell(loan, { amount: loan.amount + 5000 });
              api.flashCells({ rowNodes: node ? [node] : [], columns: ["amount"] });
              await until(
                () => (live.current.loans.find((l) => l.reference_id === loan.reference_id)?.row_version ?? 0) > 1,
                "The saved edit",
              );
              return;
            }
            case "extendOne": {
              const loan = fresh()[0];
              if (!loan) throw new Error("No untouched loan is left to extend. Reset the demo.");
              await reveal(loan);
              setExtendPreset({ period: "6" });
              setExtendLoans([loan]);
              await hold(2400);
              setExtendLoans([]);
              await extend
                .mutateAsync({
                  loans: [loan],
                  terms: {
                    extension_period: 6,
                    extension_period_unit: "months",
                    interest_rate: "2",
                    commission_rate: "0",
                    tds_flag: false,
                  },
                })
                .catch(() => undefined);
              // The extension waits for approval now: let the grid learn it, so the next step skips this loan.
              await until(() => live.current.awaiting.has(loan.reference_id), "The extension waiting for approval");
              return;
            }
            case "paidOff": {
              const loan = fresh()[0];
              if (!loan) throw new Error("No untouched loan is left to mark paid off. Reset the demo.");
              await reveal(loan);
              setPaidOffLoan(loan);
              await hold(2400);
              setPaidOffLoan(null);
              await paidOff
                .mutateAsync({
                  loan,
                  body: { paidoff_date: todayIso(), interest_rate: "2", commission_rate: "0", tds_flag: false },
                })
                .catch(() => undefined);
              return;
            }
            case "deleteSeveral": {
              const loans = fresh().slice(0, 3);
              if (loans.length < 3) throw new Error("Fewer than three untouched loans are left. Reset the demo.");
              await reveal(loans[0]!);
              const nodes = loans.flatMap((l) => api.getRowNode(l.reference_id) ?? []);
              api.setNodesSelected({ nodes, newValue: true });
              await hold(1200);
              setConfirm({ loans });
              await hold(2400);
              await confirmDelete(loans);
              return;
            }
            default:
              throw new Error(`Unknown demo command ${command}`);
          }
        }
      : null,
  );

  const total = loansQuery.data?.length ?? 0;
  const actionable = selected.filter((l) => !awaitingApproval.has(l.reference_id));
  const deletable = actionable;

  return (
    <section className="flex h-full min-h-0 flex-col gap-3 p-4">
      <div className="flex flex-wrap items-center gap-2">
        {canWrite ? (
          <>
            <Button onClick={() => setNewLoanOpen(true)}>
              <Plus /> {ledger.list === "loans" ? "New loan" : "New Deposit"}
            </Button>
          </>
        ) : null}
        {canWrite && ledger.approvals ? (
          <>
            <Button variant="outline" disabled={actionable.length === 0} onClick={() => setExtendLoans(actionable)}>
              <CalendarPlus /> {actionable.length > 1 ? `Extend ${actionable.length} loans` : "Extend loan"}
            </Button>
            <Button variant="outline" disabled={deletable.length === 0} onClick={() => askDelete(deletable)}>
              <Trash2 /> {deletable.length > 1 ? `Delete ${deletable.length} loans` : "Delete loan"}
            </Button>
            {__API_MOCK__ ? (
              <Button
                variant="ghost"
                onClick={() => void simulateOtherUser()}
                title="Demo: edits a row on the server, as another user would"
              >
                <FlaskConical /> Simulate someone else&apos;s edit
              </Button>
            ) : null}
          </>
        ) : null}
        <Button variant="outline" onClick={onOpenExport}>
          <Download /> Export
        </Button>
        <div className="relative ml-auto w-72">
          <Search className="pointer-events-none absolute left-2.5 top-2.5 size-4 text-muted-foreground" />
          <Input
            className="pl-8"
            placeholder="Search all columns"
            value={quickFilter}
            onChange={(e) => setQuickFilter(e.target.value)}
            aria-label="Search all columns"
          />
        </div>
      </div>

      <div className="min-h-0 flex-1">
        {loansQuery.isError ? (
          // An unreadable loan book must never look like an empty one (CLAUDE.md).
          <div className="flex h-full flex-col items-center justify-center gap-3 rounded-md border border-border">
            <p className="text-sm">
              The {ledger.nouns} could not be loaded. Nothing is shown rather than a partial list.
            </p>
            <Button variant="outline" onClick={() => void loansQuery.refetch()}>
              Try again
            </Button>
          </div>
        ) : (
          <AgGridReact<Loan>
            ref={gridRef}
            theme={gridTheme}
            rowData={loansQuery.data}
            getRowHeight={getRowHeight}
            loading={loansQuery.isPending}
            columnDefs={columnDefs}
            defaultColDef={defaultColDef}
            context={context}
            getRowId={getRowId}
            rowClassRules={rowClassRules}
            // selectAll "filtered": the header box takes only rows that pass the filters and the quick search (Q80).
            rowSelection={
              // Rows are selected for bulk actions only, which a list without approvals does not have.
              canWrite && ledger.approvals
                ? { mode: "multiRow", checkboxes: true, headerCheckbox: true, selectAll: "filtered" }
                : undefined
            }
            quickFilterText={quickFilter}
            readOnlyEdit
            onCellEditRequest={onCellEditRequest}
            stopEditingWhenCellsLoseFocus
            enterNavigatesVerticallyAfterEdit
            onSelectionChanged={onSelectionChanged}
            onFilterChanged={onFilterChanged}
            onModelUpdated={(e) => setShown(e.api.getDisplayedRowCount())}
            noRowsOverlayComponent={NoLoansOverlay}
            noRowsOverlayComponentParams={{ nouns: ledger.nouns }}
          />
        )}
      </div>

      <footer className="flex items-center justify-between text-xs text-muted-foreground">
        <span>
          {loansQuery.isPending ? `Loading ${ledger.nouns}…` : `Showing ${shown ?? total} of ${total} ${ledger.nouns}`}
          {awaitingApproval.size > 0 ? <span> · {awaitingApproval.size} awaiting approval</span> : null}
          {matchesQuery.isError ? <span> · matches with the other list could not be checked</span> : null}
        </span>
        <span aria-live="polite">{saving ? "Saving…" : canWrite ? "All changes saved" : "Read only"}</span>
      </footer>

      <NewLoanDialog
        open={newLoanOpen}
        onOpenChange={setNewLoanOpen}
        onCreate={(loan) => create.mutateAsync(loan)}
        busy={create.isPending}
        noun={ledger.noun}
      />
      <DepositExtendDialog
        deposit={extendRow}
        onOpenChange={(open) => (open ? undefined : setExtendRow(null))}
        busy={extendNow.isPending}
        onSubmit={(body) => {
          const loan = extendRow!;
          setExtendRow(null);
          extendNow.mutate({ loan, body });
        }}
      />
      <ExtendDialog
        loans={extendLoans}
        onOpenChange={(open) => (open ? undefined : setExtendLoans([]))}
        busy={extend.isPending}
        preset={extendPreset}
        onSubmit={(terms) => {
          const loans = extendLoans;
          setExtendLoans([]);
          extend.mutate({ loans, terms }, { onSettled: () => gridRef.current?.api.deselectAll() });
        }}
      />
      <PaidOffDialog
        loan={paidOffLoan}
        onOpenChange={(open) => (open ? undefined : setPaidOffLoan(null))}
        busy={paidOff.isPending}
        onSubmit={(body) => {
          const loan = paidOffLoan!;
          setPaidOffLoan(null);
          paidOff.mutate({ loan, body });
        }}
      />
      <ConfirmDialog
        open={confirm !== null}
        onOpenChange={(open) => (open ? undefined : setConfirm(null))}
        title={
          confirm && confirm.loans.length > 1 ? `Delete ${confirm.loans.length} loans?` : `Delete this ${ledger.noun}?`
        }
        description={
          confirm && confirm.loans.length > 1
            ? `Deleting several loans needs an owner's approval. They stay in the ledger until it is approved. ${loanIdsText(confirm.loans)}`
            : `${ledger.Noun} ${confirm?.loans[0]?.reference_id ?? ""} will be deleted. This cannot be undone here.`
        }
        confirmLabel={confirm && confirm.loans.length > 1 ? "Send for approval" : "Delete"}
        destructive
        onConfirm={() => confirm && void confirmDelete(confirm.loans)}
      />
    </section>
  );
}
