// The Reports tab (rule 13, Q72). Top: the calculator. It picks the active securities by filter (the
// server's calculator takes filters, not ids), works every row and the totals out with
// POST /api/calculations (nothing is stored), and lets the person untick securities and choose a unit per
// security in Both mode. Send for approval makes a pending report (POST /api/reports). Bottom: a history
// of every report (GET /api/reports) with a status filter; open one read-only, and print it.
import { keepPreviousData, useInfiniteQuery, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, Printer, Send } from "lucide-react";
import { useMemo, useRef, useState } from "react";
import { toast } from "sonner";
import { getApproval } from "@/api/approvals";
import { ApiError } from "@/api/client";
import { calculate, listReports, sendForApproval } from "@/api/reports";
import {
  REPORT_STATUSES,
  type ApiReportStatus,
  type CalculatorBody,
  type ReportListStatus,
  type ReportRow,
  type ReportUnit,
  type RowOverride,
} from "@/api/types";
import { can } from "@/auth/permissions";
import { useRole } from "@/auth/role";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { hold, until, useDemoTarget } from "@/demo/bus";
import { MODE_LABEL } from "@/features/approvals/approvalFlow";
import { approvalsKey, useApproval } from "@/features/approvals/useApprovals";
import { rateProblem, rateToSend, wholeNumber } from "@/lib/money";
import { navigate, printPathOf } from "@/lib/route";
import { cn, formatDate, formatWhen } from "@/lib/utils";
import { ReportLifecycle } from "./ReportLifecycle";
import { ReportTable } from "./ReportTable";

const STATUS_CLASS: Record<ApiReportStatus, string> = {
  pending: "status-pending",
  approved: "status-active",
  rejected: "status-overdue",
  reverted: "status-paidoff",
};
const STATUS_LABEL: Record<ApiReportStatus, string> = {
  pending: "Pending",
  approved: "Approved",
  rejected: "Rejected",
  reverted: "Reverted",
};

type Mode = CalculatorBody["mode"];
const MAX_ROWS = 2000; // the API's cap on one report
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

export function ReportsTab({ onOpenApprovals }: { onOpenApprovals?: () => void }) {
  const { role } = useRole();
  const canMake = can(role, "report.write");
  const client = useQueryClient();

  // The calculator's inputs. Text stays text until it is checked.
  const [borrower, setBorrower] = useState("");
  const [borrowerGroup, setBorrowerGroup] = useState("");
  const [depositor, setDepositor] = useState("");
  const [depositorGroup, setDepositorGroup] = useState("");
  const [dueMonths, setDueMonths] = useState<number[]>([]);
  const [allSecurities, setAllSecurities] = useState(false);
  const [mode, setMode] = useState<Mode>("Monthly");
  const [interest, setInterest] = useState(""); // no default: the person types the annual rates (Q115)
  const [tds, setTds] = useState(false);
  const [commission, setCommission] = useState("");
  const [period, setPeriod] = useState("3");
  const [unit, setUnit] = useState<ReportUnit>("months");
  const [rowUnits, setRowUnits] = useState<Record<string, ReportUnit>>({});
  const [left, setLeft] = useState<string[]>([]); // reference ids the person unticked
  const [sending, setSending] = useState(false);
  const [sent, setSent] = useState<string | null>(null);

  // The history.
  const [filter, setFilter] = useState<ReportListStatus>("all");
  const [openId, setOpenId] = useState<string | null>(null);

  const filters = useMemo(() => {
    const text = (value: string) => (value.trim() ? value.trim() : undefined);
    return {
      borrower_name: text(borrower),
      borrower_group: text(borrowerGroup),
      depositor_name: text(depositor),
      depositor_group: text(depositorGroup),
      due_month: dueMonths.length > 0 ? [...dueMonths].sort((a, b) => a - b) : undefined,
    };
  }, [borrower, borrowerGroup, depositor, depositorGroup, dueMonths]);
  const hasFilter = Object.values(filters).some((v) => v !== undefined);

  const periodNumber = wholeNumber(period, 0, 999);
  const periodProblem =
    periodNumber === null || periodNumber < 1
      ? periodNumber === 0
        ? "Period must be 1 to 999. A same-day row (0) can only be set later, with Modify."
        : "Period must be a whole number from 1 to 999."
      : null;
  const interestProblem = rateProblem(interest, "interest");
  const commissionProblem = rateProblem(commission, "commission");
  const effectiveUnit: ReportUnit = mode === "Monthly" ? "months" : mode === "Daily" ? "days" : unit;
  const problems = [periodProblem, interestProblem, commissionProblem].filter((p): p is string => p !== null);

  /** A security's own unit in Both mode, when it differs from the one chosen above. */
  const overrides: RowOverride[] =
    mode === "Both"
      ? Object.entries(rowUnits)
          .filter(([, u]) => u !== effectiveUnit)
          .map(([reference_id, u]) => ({ reference_id, extension_period_unit: u }))
          .sort((a, b) => a.reference_id.localeCompare(b.reference_id))
      : [];

  const body: CalculatorBody | null =
    (hasFilter || allSecurities) && problems.length === 0
      ? {
          mode,
          interest_rate: rateToSend(interest)!,
          commission_rate: rateToSend(commission)!,
          extension_period: periodNumber!,
          extension_period_unit: effectiveUnit,
          tds_flag: tds,
          filters: hasFilter ? filters : {},
          overrides,
        }
      : null;

  const calc = useQuery({
    queryKey: ["calculation", body],
    queryFn: () => calculate(body!),
    enabled: body !== null,
    placeholderData: keepPreviousData,
    retry: false,
  });
  const lines = body === null ? [] : (calc.data?.lines ?? []);
  const included = lines.filter((l) => !left.includes(l.reference_id));
  const rows: ReportRow[] = included.map((line, i) => ({
    ...line,
    depositor_group: line.depositor_group ?? null,
    id: i + 1,
    report_id: "calculation",
    paidoff_date: null,
    row_version: 1,
  }));
  const tooMany = included.length > MAX_ROWS;

  const toggleLeft = (ref: string) => setLeft((l) => (l.includes(ref) ? l.filter((r) => r !== ref) : [...l, ref]));
  const toggleMonth = (month: number) =>
    setDueMonths((m) => (m.includes(month) ? m.filter((x) => x !== month) : [...m, month]));

  async function send(only?: string[]): Promise<string | null> {
    if (!body) return null;
    const chosen = only ?? included.map((l) => l.reference_id);
    setSending(true);
    try {
      const { filters: _filters, overrides: _overrides, ...inputs } = body; // eslint-disable-line @typescript-eslint/no-unused-vars
      const created = await sendForApproval({
        ...inputs,
        records: chosen.map((reference_id) => {
          const own = mode === "Both" ? rowUnits[reference_id] : undefined;
          return own ? { reference_id, extension_period_unit: own } : { reference_id };
        }),
      });
      setSent(created.report_id);
      setLeft([]);
      setRowUnits({});
      toast.success(`Report ${created.report_id} sent for approval.`);
      await client.invalidateQueries({ queryKey: approvalsKey });
      return created.report_id;
    } catch (error) {
      toast.error(
        error instanceof ApiError
          ? `The report was not sent (${error.code}).`
          : "The server could not be reached. Nothing was sent.",
      );
      return null;
    } finally {
      setSending(false);
    }
  }

  // The guided demo (the stand-in server only): a 7-security, 3-month report, sent.
  const live = useRef({ calc: calc.data, send });
  live.current = { calc: calc.data, send };
  useDemoTarget(
    "reports",
    __API_MOCK__
      ? async (command) => {
          if (command !== "makeReport") throw new Error(`Unknown demo command ${command}`);
          const pending = await import("@/api/approvals").then((m) => m.listApprovals("pending"));
          const taken = new Set(
            (await Promise.all(pending.map((p) => getApproval(p.report_id)))).flatMap((d) =>
              d.records.flatMap((r) => (r.reference_id ? [r.reference_id] : [])),
            ),
          );
          setSent(null);
          setLeft([]);
          setMode("Monthly");
          setInterest("2");
          setCommission("1");
          setTds(false);
          setPeriod("3");
          setAllSecurities(true);
          const everyLine = await until(
            () => (live.current.calc?.lines.length ? live.current.calc.lines : null),
            "The securities",
          );
          const chosen = everyLine.filter((l) => !taken.has(l.reference_id)).slice(0, 7);
          if (chosen.length < 7) throw new Error("Fewer than seven untouched securities are left. Reset the demo.");
          const keep = new Set(chosen.map((l) => l.reference_id));
          setLeft(everyLine.map((l) => l.reference_id).filter((ref) => !keep.has(ref)));
          await hold(2200);
          const id = await live.current.send(chosen.map((l) => l.reference_id));
          if (!id) throw new Error("The report was not sent.");
          await hold(1500);
        }
      : null,
  );

  const history = useInfiniteQuery({
    queryKey: [...approvalsKey, "history", filter],
    queryFn: ({ pageParam }) => listReports(filter, pageParam),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor ?? null,
  });
  const items = history.data?.pages.flatMap((p) => p.items) ?? [];
  const detail = useApproval(openId);

  return (
    <section className="flex h-full min-h-0 flex-col gap-6 overflow-y-auto p-4">
      {canMake ? (
        <div className="flex flex-col gap-3" aria-label="Calculator" role="group">
          <h2 className="text-base font-semibold">Calculator</h2>
          <div className="grid gap-4 lg:grid-cols-[minmax(0,22rem)_minmax(0,1fr)]">
            <div className="flex min-w-0 flex-col gap-2">
              <p className="text-sm text-muted-foreground">Choose securities: every active security that matches.</p>
              <Input
                placeholder="Borrower (exact name)"
                aria-label="Borrower"
                value={borrower}
                onChange={(e) => setBorrower(e.target.value)}
              />
              <Input
                placeholder="Borrower group"
                aria-label="Borrower group"
                value={borrowerGroup}
                onChange={(e) => setBorrowerGroup(e.target.value)}
              />
              <Input
                placeholder="Depositor (exact name)"
                aria-label="Depositor"
                value={depositor}
                onChange={(e) => setDepositor(e.target.value)}
              />
              <Input
                placeholder="Depositor group"
                aria-label="Depositor group"
                value={depositorGroup}
                onChange={(e) => setDepositorGroup(e.target.value)}
              />
              <div className="flex flex-wrap gap-1" role="group" aria-label="Due month">
                {MONTHS.map((name, i) => (
                  <Button
                    key={name}
                    size="sm"
                    variant={dueMonths.includes(i + 1) ? "default" : "outline"}
                    aria-pressed={dueMonths.includes(i + 1)}
                    onClick={() => toggleMonth(i + 1)}
                  >
                    {name}
                  </Button>
                ))}
              </div>
              <label className="flex items-center gap-2 text-sm">
                <input type="checkbox" checked={allSecurities} onChange={(e) => setAllSecurities(e.target.checked)} />
                All active securities
              </label>
            </div>

            <div className="flex min-w-0 flex-col gap-3">
              <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
                <label className="grid gap-1 text-sm">
                  <span className="text-muted-foreground">Mode</span>
                  <Select aria-label="Mode" value={mode} onChange={(e) => setMode(e.target.value as Mode)}>
                    <option value="Monthly">Monthly</option>
                    <option value="Daily">Daily</option>
                    <option value="Both">Both</option>
                  </Select>
                </label>
                <label className="grid gap-1 text-sm">
                  <span className="text-muted-foreground">Annual Interest Rate (%)</span>
                  <Input
                    type="number"
                    min={0}
                    max={100}
                    step="any"
                    aria-label="Annual Interest Rate (%)"
                    value={interest}
                    onChange={(e) => setInterest(e.target.value)}
                  />
                </label>
                <label className="grid gap-1 text-sm">
                  <span className="text-muted-foreground">Period (1 to 999)</span>
                  <Input
                    type="number"
                    min={1}
                    max={999}
                    aria-label="Period"
                    value={period}
                    onChange={(e) => setPeriod(e.target.value)}
                  />
                </label>
                <label className="grid gap-1 text-sm">
                  <span className="text-muted-foreground">Unit</span>
                  <Select
                    aria-label="Unit"
                    value={effectiveUnit}
                    disabled={mode !== "Both"}
                    onChange={(e) => setUnit(e.target.value as ReportUnit)}
                  >
                    <option value="months">Months</option>
                    <option value="days">Days</option>
                  </Select>
                </label>
                <label className="grid gap-1 text-sm">
                  <span className="text-muted-foreground">Annual Commission Rate (%)</span>
                  <Input
                    type="number"
                    min={0}
                    max={100}
                    step="any"
                    aria-label="Annual Commission Rate (%)"
                    value={commission}
                    onChange={(e) => setCommission(e.target.value)}
                  />
                </label>
                <label className="flex items-center gap-2 text-sm">
                  <input type="checkbox" checked={tds} onChange={(e) => setTds(e.target.checked)} />
                  TDS
                </label>
              </div>

              {lines.length > 0 ? (
                <ul
                  className="max-h-48 overflow-y-auto rounded-md border border-border text-sm"
                  aria-label="Securities in this report"
                >
                  {lines.map((l) => (
                    <li
                      key={l.reference_id}
                      className="flex items-center gap-2 border-b border-border p-2 last:border-b-0"
                    >
                      <label className="flex min-w-0 flex-1 cursor-pointer items-center gap-2">
                        <input
                          type="checkbox"
                          checked={!left.includes(l.reference_id)}
                          onChange={() => toggleLeft(l.reference_id)}
                          aria-label={`Include ${l.reference_id}`}
                        />
                        <span className="font-medium">{l.reference_id}</span>
                        <span className="truncate text-muted-foreground">{l.borrower_name}</span>
                      </label>
                      {mode === "Both" ? (
                        <Select
                          className="h-7 w-24"
                          aria-label={`Unit for ${l.reference_id}`}
                          value={rowUnits[l.reference_id] ?? effectiveUnit}
                          onChange={(e) =>
                            setRowUnits((u) => ({ ...u, [l.reference_id]: e.target.value as ReportUnit }))
                          }
                        >
                          <option value="months">months</option>
                          <option value="days">days</option>
                        </Select>
                      ) : null}
                    </li>
                  ))}
                </ul>
              ) : null}

              {hasFilter || allSecurities
                ? problems.map((problem) => (
                    <p key={problem} role="alert" className="text-sm text-destructive">
                      {problem}
                    </p>
                  ))
                : null}
              {tooMany ? (
                <p role="alert" className="text-sm text-destructive">
                  A report holds at most {MAX_ROWS} securities. Narrow the choice.
                </p>
              ) : null}
              {calc.isError ? (
                <p role="alert" className="text-sm text-destructive">
                  The rows could not be worked out
                  {calc.error instanceof ApiError ? ` (${calc.error.code})` : ""}.
                </p>
              ) : null}
              <div className="flex flex-wrap items-center gap-3">
                <Button
                  disabled={
                    body === null || sending || calc.isPending || calc.isError || included.length === 0 || tooMany
                  }
                  onClick={() => void send()}
                >
                  <Send /> Send for approval
                </Button>
                {sent ? (
                  <span className="text-sm" role="status">
                    Sent as {sent}.{" "}
                    {onOpenApprovals ? (
                      <button className="underline" onClick={onOpenApprovals}>
                        Open Approvals
                      </button>
                    ) : null}
                  </span>
                ) : null}
              </div>
            </div>
          </div>
          {rows.length > 0 ? (
            <div className="flex max-h-96 min-h-0 flex-col">
              <ReportTable records={rows} label="Calculated rows" />
            </div>
          ) : (
            <p className="text-sm text-muted-foreground">
              Choose securities by borrower, depositor, group or due month to see each row and the totals.
            </p>
          )}
        </div>
      ) : (
        <p className="text-sm text-muted-foreground">
          Only an owner or a bookkeeper can make a report. The history below is read-only.
        </p>
      )}

      <div className="flex min-h-0 flex-col gap-3" aria-label="History" role="group">
        <h2 className="text-base font-semibold">History</h2>
        {openId ? (
          <div className="flex min-h-0 flex-col gap-3">
            <div className="flex flex-wrap items-center gap-2">
              <Button variant="ghost" size="sm" onClick={() => setOpenId(null)}>
                <ArrowLeft /> Back to the list
              </Button>
              <h3 className="text-sm font-semibold">{openId}</h3>
              {detail.data ? (
                <span className={cn("chip", STATUS_CLASS[detail.data.status])}>{STATUS_LABEL[detail.data.status]}</span>
              ) : null}
              <span className="text-xs text-muted-foreground">Read-only</span>
              <Button
                className="ml-auto"
                variant="outline"
                size="sm"
                onClick={() => navigate(printPathOf(openId))}
                disabled={!detail.data}
              >
                <Printer /> Print
              </Button>
            </div>
            {detail.data ? (
              <>
                <ReportLifecycle report={detail.data} onDeleted={() => setOpenId(null)} />
                {detail.data.modified_by_role && detail.data.modified_at ? (
                  <p className="text-sm">
                    Modified by {detail.data.modified_by_role}, {formatWhen(detail.data.modified_at)}
                  </p>
                ) : null}
                <div className="flex max-h-[28rem] min-h-0 flex-col">
                  <ReportTable records={detail.data.records} label={`Rows of ${openId}`} />
                </div>
              </>
            ) : detail.isError ? (
              <p role="alert" className="text-sm text-destructive">
                This report could not be loaded.
              </p>
            ) : (
              <p className="text-sm text-muted-foreground">Loading the report…</p>
            )}
          </div>
        ) : (
          <>
            <div className="flex flex-wrap gap-1" role="tablist" aria-label="History status">
              {(["all", ...REPORT_STATUSES] as const).map((s) => (
                <Button
                  key={s}
                  size="sm"
                  variant={filter === s ? "default" : "outline"}
                  role="tab"
                  aria-selected={filter === s}
                  onClick={() => setFilter(s)}
                >
                  {s === "all" ? "All" : STATUS_LABEL[s]}
                </Button>
              ))}
            </div>
            <ul className="flex flex-col gap-2">
              {history.isPending ? <li className="text-sm text-muted-foreground">Loading reports…</li> : null}
              {history.isError ? <li className="text-sm text-destructive">The history could not be loaded.</li> : null}
              {history.isSuccess && items.length === 0 ? (
                <li className="text-sm text-muted-foreground">No {filter === "all" ? "" : filter} reports.</li>
              ) : null}
              {items.map((item) => (
                <li key={item.report_id}>
                  <button
                    onClick={() => setOpenId(item.report_id)}
                    className="flex w-full flex-wrap items-center justify-between gap-2 rounded-md border border-border p-3 text-left text-sm hover:bg-muted"
                  >
                    <span className="font-medium">{item.report_id}</span>
                    <span className="text-xs text-muted-foreground">
                      {MODE_LABEL[item.mode]} · {item.record_count}{" "}
                      {item.record_count === 1 ? "security" : "securities"} · {formatDate(item.created_at.slice(0, 10))}
                    </span>
                    <span className={cn("chip", STATUS_CLASS[item.status])}>{STATUS_LABEL[item.status]}</span>
                  </button>
                </li>
              ))}
            </ul>
            {history.hasNextPage ? (
              <div>
                <Button
                  variant="outline"
                  size="sm"
                  disabled={history.isFetchingNextPage}
                  onClick={() => void history.fetchNextPage()}
                >
                  Load more
                </Button>
              </div>
            ) : null}
          </>
        )}
      </div>
    </section>
  );
}
