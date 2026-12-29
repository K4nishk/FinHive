// The Securities and Deposits tabs (`ledger`): an Excel-style grid over every row of one list, for the owner and the bookkeeper to edit
// and for a viewer to read. Decisions it carries (wave-2/DECISIONS_2026-12-02.md):
//   Q29 AG Grid Community; the desktop's exact and month filters; a "⋯" menu, not right-click.
//   Q30 every page through the cursor, then client-side sort and filter (to about 10,000 securities).
//   Q31 /api/securities/{reference_id} with If-Match.   Q32 only cell edits are optimistic.
//   Q33 deleting several securities is a proposal (202).   Q34 a viewer gets a read-only grid.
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
import { BarChart3, CalendarPlus, Download, FlaskConical, Plus, Search, Trash2 } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { toast } from "sonner";
import { until, hold, useDemoTarget } from "@/demo/bus";
import { todayIso } from "@/lib/dates";
import { SECURITY_STATUSES, type Security, type SecurityPatch, type SecurityStatus } from "@/api/types";
import { can } from "@/auth/permissions";
import { useRole } from "@/auth/role";
import { Button, type ButtonProps } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { AMOUNT_PROBLEM, MAX_AMOUNT, wholeNumber } from "@/lib/money";
import { formatInr } from "@/lib/utils";
import { useAwaitingRefs } from "@/features/approvals/useApprovals";
import { ExtendDialog, securityIdsText, PaidOffDialog } from "./ActionDialogs";
import { ExactValueFilter } from "./ExactValueFilter";
import { DEPOSITS, SECURITIES, waitingText, type Ledger, type PickedRows } from "./ledger";
import { NewSecurityDialog } from "./NewSecurityDialog";
import { DESKTOP_WIDTHS, PHONE_SELECTION, toPhoneColumns, useNarrowPhone, usePhoneWidth } from "./phoneColumns";
import { ReferenceCell } from "./ReferenceCell";
import { RowActions, type SecurityGridContext } from "./RowActions";
import { scaleOf } from "@/features/settings/preferences";
import { usePreferences } from "@/features/settings/usePreferences";
import { duplicateOf, useCellEdits, useSecurityWrites, useSecurities, useMatches } from "./useSecurities";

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
const phoneTheme = gridTheme.withParams({ cellHorizontalPadding: 4, headerFontSize: 11, iconSize: 14, rowHeight: 36 });

/** The grid at a person's own text sizes; the normal sizes keep the grid's own heights. */
function themeAt(phone: boolean, values: number, headings: number) {
  const base = phone ? phoneTheme : gridTheme;
  if (values === 1 && headings === 1) return base;
  return base.withParams({
    fontSize: Math.round(13 * values),
    headerFontSize: Math.round((phone ? 11 : 13) * headings),
    rowHeight: Math.round(36 * Math.max(1, values)),
    headerHeight: Math.round(40 * Math.max(1, headings)),
  });
}

/** Larger text needs wider columns, or the amounts end in "…". */
function widened(defs: ColDef<Security>[], scale: number): ColDef<Security>[] {
  if (scale === 1) return defs;
  // 200 is the grid's own width, which the two name columns have.
  return defs.map((def) => (def.colId === "actions" ? def : { ...def, width: Math.round((def.width ?? 200) * scale) }));
}

const EDITABLE = new Set<keyof SecurityPatch>([
  "borrower_name",
  "borrower_group",
  "depositor_name",
  "depositor_group",
  "amount",
  "status",
  "due_date", // only where it is empty (canEditCell): Q101's "set a due date first"
]);

/** A cell the grid lets a person edit. A due date can be SET where a security has none, never changed. */
export function canEditCell(field: keyof SecurityPatch | undefined, security: Security | undefined): boolean {
  if (!field || !EDITABLE.has(field)) return false;
  return field !== "due_date" || (security !== undefined && !security.due_date);
}

const statusClass: CellClassRules<Security, SecurityStatus> = {
  "status-active": (p) => p.value === "Active",
  "status-overdue": (p) => p.value === "Overdue",
  "status-pending": (p) => p.value === "Pending",
  "status-paidoff": (p) => p.value === "Paidoff",
};

const EMPTY: ReadonlySet<string> = new Set();
const MARKED_ROW_HEIGHT = 52;

const exactFilter = { filter: ExactValueFilter, filterParams: { kind: "exact" } };
const monthFilter = { filter: ExactValueFilter, filterParams: { kind: "month" } };
const dateText = (p: ValueFormatterParams<Security, string | null>) =>
  p.value ? new Date(`${p.value}T00:00:00`).toLocaleDateString("en-IN") : "";

/** Turns what the editor produced into a typed change, or a reason to refuse it. */
export function toPatch(field: keyof SecurityPatch, raw: unknown): SecurityPatch | string {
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
    return SECURITY_STATUSES.includes(raw as SecurityStatus)
      ? { status: raw as SecurityStatus }
      : "Pick a status from the list.";
  }
  const text = String(raw ?? "").trim();
  if (field === "depositor_group") return { depositor_group: text || null };
  return text ? { [field]: text } : "This field cannot be empty.";
}

/** Deselects every selected row that the current filters or quick search hide. Returns how many it dropped. */
export function dropHiddenSelection(api: GridApi<Security>): number {
  const shown = new Set<string>();
  api.forEachNodeAfterFilter((node) => {
    if (node.id) shown.add(node.id);
  });
  const hidden = api.getSelectedNodes().filter((node) => node.id !== undefined && !shown.has(node.id));
  if (hidden.length > 0) api.setNodesSelected({ nodes: hidden, newValue: false });
  return hidden.length;
}

/** A toolbar button: its icon and words; on a phone the icon alone, with the words for a screen reader. */
function Action({ icon, label, ...button }: ButtonProps & { icon: ReactNode; label: string }) {
  return (
    <Button variant="outline" {...button} className="max-md:w-10 max-md:px-0">
      {icon}
      <span className="max-md:sr-only">{label}</span>
    </Button>
  );
}

/** The grid's empty state, as a component: AG Grid's own empty-overlay option takes an HTML string, which the sink scan refuses. */
export function NoSecuritiesOverlay({ nouns = "securities" }: { nouns?: string }) {
  return <span className="ag-overlay-no-rows-center">No {nouns} match these filters.</span>;
}

/** Ids compared by their numbers: a deposit id is not zero-padded (D2026_12_10 after D2026_12_2). */
export const byReference = (a: string, b: string) => a.localeCompare(b, "en", { numeric: true });

/** The most rows one report holds (the API's cap). */
const MAX_REPORT_ROWS = 2000;

export function SpreadsheetTab({
  onOpenExport,
  onReport,
  ledger = SECURITIES,
}: {
  onOpenExport: () => void;
  /** Makes a report from these rows; `sent` clears the ticks once it has gone. */
  onReport?: (picked: PickedRows, sent: () => void) => void;
  ledger?: Ledger;
}) {
  const { role } = useRole();
  const canWrite = can(role, "security.write");
  const securitiesQuery = useSecurities(ledger);
  const awaitingQuery = useAwaitingRefs(ledger.list);
  const awaitingApproval = awaitingQuery.data ?? EMPTY;
  const [newSecurityOpen, setNewSecurityOpen] = useState(false);
  // The other list's names are suggested too: one person can be in both. Loaded when the form opens.
  const otherList = useSecurities(ledger.list === "deposits" ? SECURITIES : DEPOSITS, newSecurityOpen);
  const knownRows = useMemo(
    () => [...(securitiesQuery.data ?? []), ...(otherList.data ?? [])],
    [securitiesQuery.data, otherList.data],
  );
  const matchesQuery = useMatches();
  const matched = ledger.list === "securities" ? matchesQuery.data?.securities : matchesQuery.data?.deposits;
  const twins = useMemo<ReadonlySet<string>>(() => new Set(matched ?? []), [matched]);
  const { editCell, saving } = useCellEdits(ledger);
  const { remove, create, bulkDelete, extend, paidOff } = useSecurityWrites(ledger);
  const gridRef = useRef<AgGridReact<Security>>(null);
  const phone = usePhoneWidth();
  const narrow = useNarrowPhone();
  const sizes = usePreferences().data;
  const values = scaleOf(sizes?.value_size);
  const headings = scaleOf(sizes?.heading_size);
  const theme = useMemo(() => themeAt(phone, values, headings), [phone, values, headings]);

  const [quickFilter, setQuickFilter] = useState(""); // in state only, never in the URL (Q36)
  const [selected, setSelected] = useState<Security[]>([]);
  const [shown, setShown] = useState<number | null>(null);
  const [extendSecurities, setExtendSecurities] = useState<Security[]>([]);
  const [paidOffSecurity, setPaidOffSecurity] = useState<Security | null>(null);
  const [confirm, setConfirm] = useState<{ securities: Security[] } | null>(null);
  const [extendPreset, setExtendPreset] = useState<{ period: string } | undefined>(undefined);

  const askDelete = useCallback((securities: Security[]) => setConfirm({ securities }), []);

  const context = useMemo<SecurityGridContext>(
    () => ({
      canWrite,
      awaitingApproval,
      onDuplicate: (security) => create.mutate(duplicateOf(security)),
      onDelete: (security) => askDelete([security]),
      onExtend: (security) => setExtendSecurities([security]),
      onPaidOff: (security) => setPaidOffSecurity(security),
      noun: ledger.noun,
    }),
    [canWrite, awaitingApproval, create, askDelete, ledger],
  );

  const desktopColumns = useMemo<ColDef<Security>[]>(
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
      { field: "borrower_name", headerName: "Borrower", minWidth: 160, cellClass: "person-name", ...exactFilter },
      { field: "borrower_group", headerName: "Borrower group", width: 140, ...exactFilter },
      { field: "depositor_name", headerName: "Depositor", minWidth: 160, cellClass: "person-name", ...exactFilter },
      { field: "depositor_group", headerName: "Depositor group", width: 140, ...exactFilter },
      {
        field: "amount",
        headerName: "Amount",
        width: 140,
        type: "rightAligned",
        filter: "agNumberColumnFilter",
        cellEditor: "agNumberCellEditor",
        cellEditorParams: { min: 0, precision: 0 },
        valueFormatter: (p: ValueFormatterParams<Security, number>) => formatInr(p.value),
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
        cellEditorParams: { values: SECURITY_STATUSES },
        ...exactFilter,
      },
      {
        colId: "approval",
        headerName: "Approval",
        width: 150,
        sortable: false,
        filter: false,
        editable: false,
        valueGetter: (p: ValueGetterParams<Security>) =>
          p.data && awaitingApproval.has(p.data.reference_id) ? "Awaiting approval" : "",
      },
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
  const largest = Math.max(1, values, headings);
  const columnDefs = useMemo(
    () => (phone ? toPhoneColumns(desktopColumns, largest, narrow) : widened(desktopColumns, largest)),
    [phone, narrow, desktopColumns, largest],
  );
  // The grid keeps a drawn cell until its value changes, so the date is drawn again when its layout changes.
  useEffect(() => {
    gridRef.current?.api?.refreshCells({ columns: ["due_date"], force: true });
  }, [columnDefs]);
  const wasPhone = useRef(false);
  useEffect(() => {
    if (wasPhone.current && !phone) gridRef.current?.api?.setColumnWidths(DESKTOP_WIDTHS);
    wasPhone.current = phone;
  }, [phone]);

  const defaultColDef = useMemo<ColDef<Security>>(
    () => ({
      sortable: true,
      resizable: true,
      editable: (p) => canWrite && canEditCell(p.colDef.field as keyof SecurityPatch | undefined, p.data),
    }),
    [canWrite],
  );

  const rowClassRules = useMemo<RowClassRules<Security>>(
    () => ({ "row-pending-approval": (p) => !!p.data && awaitingApproval.has(p.data.reference_id) }),
    [awaitingApproval],
  );

  // A marked row holds two lines, so only it is taller. The matches arrive after the rows do.
  const getRowHeight = useCallback(
    (p: RowHeightParams<Security>) =>
      p.data && twins.has(p.data.reference_id) ? Math.round(MARKED_ROW_HEIGHT * Math.max(1, values)) : undefined,
    [twins, values],
  );
  useEffect(() => {
    const api = gridRef.current?.api;
    api?.resetRowHeights();
    api?.refreshCells({ columns: ["reference_id"], force: true });
  }, [twins, values]);

  // readOnlyEdit: the grid never changes its own rows. Every edit goes through the query cache,
  // so the screen and the server can only disagree for as long as a request is in flight.
  const onCellEditRequest = useCallback(
    (event: CellEditRequestEvent<Security>) => {
      const field = event.colDef.field as keyof SecurityPatch | undefined;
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

  const onSelectionChanged = useCallback((event: SelectionChangedEvent<Security>) => {
    setSelected(event.api.getSelectedRows());
  }, []);

  // A filter change must never leave a hidden row selected: a bulk action only touches rows in view (Q80).
  const onFilterChanged = useCallback((event: FilterChangedEvent<Security>) => dropHiddenSelection(event.api), []);

  const getRowId = useCallback((p: GetRowIdParams<Security>) => p.data.reference_id, []);

  /** The ticked rows, or every row the filters show; a paid-off row has nothing to work out. */
  function report() {
    const rows = [...selected];
    if (rows.length === 0) {
      gridRef.current?.api.forEachNodeAfterFilterAndSort((node) => (node.data ? rows.push(node.data) : undefined));
    }
    const ids = rows.filter((row) => row.status !== "Paidoff").map((row) => row.reference_id);
    if (ids.length === 0) toast.error(`These ${ledger.nouns} are paid off, so there is nothing to report on.`);
    else if (ids.length > MAX_REPORT_ROWS)
      toast.error(`A report holds at most ${MAX_REPORT_ROWS} ${ledger.nouns}. Filter or tick fewer.`);
    else onReport?.({ list: ledger.list, ids }, () => gridRef.current?.api.deselectAll());
  }

  async function confirmDelete(securities: Security[]) {
    setConfirm(null);
    if (securities.length === 1) {
      remove.mutate(securities[0]!);
    } else {
      await bulkDelete.mutateAsync(securities).catch(() => undefined); // the mutation's toast has said why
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
      `Someone else just edited security ${target.reference_id}. Edit any of its cells now to see the 409 roll back.`,
    );
    const node = api.getRowNode(target.reference_id);
    if (node) api.ensureNodeVisible(node, "middle");
    api.flashCells({ rowNodes: node ? [node] : [] });
  }

  // ---- The guided demo's commands. They go through the same paths a person's clicks do. --------
  const live = useRef({ securities: securitiesQuery.data ?? [], awaiting: awaitingApproval, saving });
  live.current = { securities: securitiesQuery.data ?? [], awaiting: awaitingApproval, saving };

  /** Securities the demo may act on: active, untouched since the seed, and not waiting on an approval. */
  const fresh = () =>
    live.current.securities.filter(
      (l) => l.status === "Active" && l.row_version === 1 && !live.current.awaiting.has(l.reference_id),
    );
  const gridApi = () => until(() => gridRef.current?.api, "The ledger");
  const reveal = async (security: Security) => {
    const api = await gridApi();
    const node = api.getRowNode(security.reference_id);
    if (node) api.ensureNodeVisible(node, "middle");
    return node;
  };

  useDemoTarget(
    "securities",
    __API_MOCK__ && ledger.list === "securities"
      ? async (command, arg) => {
          const api = await gridApi();
          await until(() => live.current.securities.length > 0, "The securities");
          switch (command) {
            case "reset":
              setQuickFilter("");
              setExtendSecurities([]);
              setPaidOffSecurity(null);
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
              const security = fresh()[0];
              if (!security) throw new Error("No untouched security is left to edit. Reset the demo.");
              const node = await reveal(security);
              editCell(security, { amount: security.amount + 5000 });
              api.flashCells({ rowNodes: node ? [node] : [], columns: ["amount"] });
              await until(
                () =>
                  (live.current.securities.find((l) => l.reference_id === security.reference_id)?.row_version ?? 0) > 1,
                "The saved edit",
              );
              return;
            }
            case "extendOne": {
              const security = fresh()[0];
              if (!security) throw new Error("No untouched security is left to extend. Reset the demo.");
              await reveal(security);
              setExtendPreset({ period: "6" });
              setExtendSecurities([security]);
              await hold(2400);
              setExtendSecurities([]);
              await extend
                .mutateAsync({
                  securities: [security],
                  terms: {
                    extension_period: 6,
                    extension_period_unit: "months",
                    interest_rate: "2",
                    commission_rate: "0",
                    tds_flag: false,
                  },
                })
                .catch(() => undefined);
              // The extension waits for approval now: let the grid learn it, so the next step skips this security.
              await until(() => live.current.awaiting.has(security.reference_id), "The extension waiting for approval");
              return;
            }
            case "paidOff": {
              const security = fresh()[0];
              if (!security) throw new Error("No untouched security is left to mark paid off. Reset the demo.");
              await reveal(security);
              setPaidOffSecurity(security);
              await hold(2400);
              setPaidOffSecurity(null);
              await paidOff
                .mutateAsync({
                  security,
                  body: { paidoff_date: todayIso(), interest_rate: "2", commission_rate: "0", tds_flag: false },
                })
                .catch(() => undefined);
              return;
            }
            case "deleteSeveral": {
              const securities = fresh().slice(0, 3);
              if (securities.length < 3)
                throw new Error("Fewer than three untouched securities are left. Reset the demo.");
              await reveal(securities[0]!);
              const nodes = securities.flatMap((l) => api.getRowNode(l.reference_id) ?? []);
              api.setNodesSelected({ nodes, newValue: true });
              await hold(1200);
              setConfirm({ securities });
              await hold(2400);
              await confirmDelete(securities);
              return;
            }
            default:
              throw new Error(`Unknown demo command ${command}`);
          }
        }
      : null,
  );

  const total = securitiesQuery.data?.length ?? 0;
  const actionable = selected.filter((l) => !awaitingApproval.has(l.reference_id));
  const deletable = actionable;
  const waiting = selected.length - actionable.length;

  return (
    <section className="flex h-full min-h-0 flex-col gap-3 p-4 max-md:px-2">
      {/* On a phone the actions are one row of icons; each keeps its words for a screen reader. */}
      <div className="flex flex-wrap items-center gap-2">
        {canWrite ? (
          <>
            <Button className="max-md:px-3" onClick={() => setNewSecurityOpen(true)}>
              <Plus />
              <span>
                New <span className="max-md:sr-only">{ledger.list === "securities" ? "security" : "Deposit"}</span>
              </span>
            </Button>
          </>
        ) : null}
        {canWrite ? (
          <>
            <Action
              icon={<CalendarPlus />}
              label={actionable.length > 1 ? `Extend ${actionable.length} ${ledger.nouns}` : `Extend ${ledger.noun}`}
              disabled={actionable.length === 0}
              onClick={() => setExtendSecurities(actionable)}
            />
            {ledger.bulkDelete ? (
              <Action
                icon={<Trash2 />}
                label={deletable.length > 1 ? `Delete ${deletable.length} securities` : "Delete security"}
                disabled={deletable.length === 0}
                onClick={() => askDelete(deletable)}
              />
            ) : null}
            {__API_MOCK__ && !__DEMO_FILE__ ? (
              <Action
                icon={<FlaskConical />}
                label="Simulate someone else's edit"
                variant="ghost"
                onClick={() => void simulateOtherUser()}
                title="Demo: edits a row on the server, as another user would"
              />
            ) : null}
          </>
        ) : null}
        {canWrite && onReport ? (
          <Action
            icon={<BarChart3 />}
            label={
              selected.length > 0 ? `Report on ${selected.length} ticked` : `Report on all ${shown ?? total} shown`
            }
            disabled={selected.length === 0 && (shown ?? total) === 0}
            onClick={report}
          />
        ) : null}
        <Action icon={<Download />} label="Export" onClick={onOpenExport} />
        {canWrite && waiting > 0 ? (
          <p role="status" className="text-xs text-muted-foreground">
            {waitingText(waiting, ledger)}
          </p>
        ) : null}
        <div className="relative ml-auto w-72 max-md:w-full">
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
        {securitiesQuery.isError ? (
          // An unreadable ledger must never look like an empty one (CLAUDE.md).
          <div className="flex h-full flex-col items-center justify-center gap-3 rounded-md border border-border">
            <p className="text-sm">
              The {ledger.nouns} could not be loaded. Nothing is shown rather than a partial list.
            </p>
            <Button variant="outline" onClick={() => void securitiesQuery.refetch()}>
              Try again
            </Button>
          </div>
        ) : (
          <AgGridReact<Security>
            ref={gridRef}
            theme={theme}
            rowData={securitiesQuery.data}
            getRowHeight={getRowHeight}
            loading={securitiesQuery.isPending}
            columnDefs={columnDefs}
            selectionColumnDef={phone ? PHONE_SELECTION : undefined}
            defaultColDef={defaultColDef}
            context={context}
            getRowId={getRowId}
            rowClassRules={rowClassRules}
            // selectAll "filtered": the header box takes only rows that pass the filters and the quick search (Q80).
            rowSelection={
              // Rows are ticked for a report (both lists) and for the bulk actions (Securities).
              canWrite ? { mode: "multiRow", checkboxes: true, headerCheckbox: true, selectAll: "filtered" } : undefined
            }
            quickFilterText={quickFilter}
            readOnlyEdit
            onCellEditRequest={onCellEditRequest}
            stopEditingWhenCellsLoseFocus
            enterNavigatesVerticallyAfterEdit
            onSelectionChanged={onSelectionChanged}
            onFilterChanged={onFilterChanged}
            onModelUpdated={(e) => setShown(e.api.getDisplayedRowCount())}
            noRowsOverlayComponent={NoSecuritiesOverlay}
            noRowsOverlayComponentParams={{ nouns: ledger.nouns }}
          />
        )}
      </div>

      <footer className="flex items-center justify-between text-xs text-muted-foreground">
        <span>
          {securitiesQuery.isPending
            ? `Loading ${ledger.nouns}…`
            : `Showing ${shown ?? total} of ${total} ${ledger.nouns}`}
          {awaitingApproval.size > 0 ? <span> · {awaitingApproval.size} awaiting approval</span> : null}
          {matchesQuery.isError ? <span> · matches with the other list could not be checked</span> : null}
        </span>
        <span aria-live="polite">{saving ? "Saving…" : canWrite ? "All changes saved" : "Read only"}</span>
      </footer>

      <NewSecurityDialog
        open={newSecurityOpen}
        onOpenChange={setNewSecurityOpen}
        onCreate={(security) => create.mutateAsync(security)}
        busy={create.isPending}
        noun={ledger.noun}
        rows={knownRows}
      />
      <ExtendDialog
        noun={ledger.noun}
        nouns={ledger.nouns}
        securities={extendSecurities}
        onOpenChange={(open) => (open ? undefined : setExtendSecurities([]))}
        busy={extend.isPending}
        preset={extendPreset}
        onSubmit={(terms) => {
          const securities = extendSecurities;
          setExtendSecurities([]);
          extend.mutate({ securities, terms }, { onSettled: () => gridRef.current?.api.deselectAll() });
        }}
      />
      <PaidOffDialog
        security={paidOffSecurity}
        onOpenChange={(open) => (open ? undefined : setPaidOffSecurity(null))}
        busy={paidOff.isPending}
        onSubmit={(body) => {
          const security = paidOffSecurity!;
          setPaidOffSecurity(null);
          paidOff.mutate({ security, body });
        }}
      />
      <ConfirmDialog
        open={confirm !== null}
        onOpenChange={(open) => (open ? undefined : setConfirm(null))}
        title={
          confirm && confirm.securities.length > 1
            ? `Delete ${confirm.securities.length} securities?`
            : `Delete this ${ledger.noun}?`
        }
        description={
          confirm && confirm.securities.length > 1
            ? `Deleting several securities needs an owner's approval. They stay in the ledger until it is approved. ${securityIdsText(confirm.securities)}`
            : `${ledger.Noun} ${confirm?.securities[0]?.reference_id ?? ""} will be deleted. This cannot be undone here.`
        }
        confirmLabel={confirm && confirm.securities.length > 1 ? "Send for approval" : "Delete"}
        destructive
        onConfirm={() => confirm && void confirmDelete(confirm.securities)}
      />
    </section>
  );
}
