// The Reports tab (rule 13, Q72). Top: the calculator. Pick loans from the ledger, a mode (Monthly,
// Daily, or Both with a unit per row), interest %, TDS and commission %, a period and a unit. The
// rows and totals are worked out live by POST /api/calculations (nothing is stored). Send for
// approval makes a pending report (POST /api/reports) that then shows in Approvals. Bottom: a
// history of every report with a status filter; open one read-only, and print it.
import { keepPreviousData, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, Printer, Send } from "lucide-react";
import { useMemo, useRef, useState } from "react";
import { toast } from "sonner";
import { listApprovals } from "@/api/approvals";
import { ApiError } from "@/api/client";
import { calculate, sendForApproval } from "@/api/reports";
import {
  REPORT_STATUSES,
  type ApiReportStatus,
  type CalculatorBody,
  type Loan,
  type ReportRow,
  type ReportUnit,
} from "@/api/types";
import { can } from "@/auth/permissions";
import { useRole } from "@/auth/role";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { until, hold, useDemoTarget } from "@/demo/bus";
import { MODE_LABEL } from "@/features/approvals/approvalFlow";
import { approvalsKey, useApproval, useAwaitingRefs } from "@/features/approvals/useApprovals";
import { useLoans } from "@/features/loans/useLoans";
import { parseRate } from "@/lib/money";
import { cn, formatDate } from "@/lib/utils";
import { formatWhen, ReportPrint } from "./ReportPrint";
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
const SHOWN = 40; // matches listed under the search box

export function ReportsTab({ onOpenApprovals }: { onOpenApprovals?: () => void }) {
  const { role } = useRole();
  const canMake = can(role, "report.write");
  const client = useQueryClient();
  const loansQuery = useLoans();
  const awaiting = useAwaitingRefs().data;

  // The calculator's inputs. Text stays text until it is checked.
  const [search, setSearch] = useState("");
  const [picked, setPicked] = useState<string[]>([]);
  const [mode, setMode] = useState<Mode>("Monthly");
  const [interest, setInterest] = useState("2");
  const [tds, setTds] = useState(false);
  const [commission, setCommission] = useState("0");
  const [period, setPeriod] = useState("3");
  const [unit, setUnit] = useState<ReportUnit>("months");
  const [rowUnits, setRowUnits] = useState<Record<string, ReportUnit>>({});
  const [sending, setSending] = useState(false);
  const [sent, setSent] = useState<string | null>(null);

  // The history.
  const [filter, setFilter] = useState<ApiReportStatus | "all">("all");
  const [openId, setOpenId] = useState<string | null>(null);
  const [printing, setPrinting] = useState(false);

  const loans = loansQuery.data;
  const matches = useMemo(() => {
    const words = search.trim().toLowerCase();
    const all = (loans ?? []).filter((l) => l.status !== "Paidoff");
    if (!words) return all.slice(0, SHOWN);
    return all
      .filter((l) => `${l.reference_id} ${l.borrower_name} ${l.depositor_name}`.toLowerCase().includes(words))
      .slice(0, SHOWN);
  }, [loans, search]);

  const periodNumber = /^\d{1,3}$/.test(period) ? Number(period) : null;
  const periodProblem =
    periodNumber === null || periodNumber < 1
      ? periodNumber === 0
        ? "Period must be 1 to 999. A same-day row (0) can only be set later, with Modify."
        : "Period must be a whole number from 1 to 999."
      : null;
  const interestProblem = parseRate(interest) === null ? "Enter the interest rate." : null;
  const commissionProblem = parseRate(commission) === null ? "Enter the commission rate." : null;
  const effectiveUnit: ReportUnit = mode === "Monthly" ? "months" : mode === "Daily" ? "days" : unit;
  const problem = periodProblem ?? interestProblem ?? commissionProblem;

  const body: CalculatorBody | null =
    picked.length > 0 && !problem
      ? {
          mode,
          interest_rate: interest,
          commission_rate: commission,
          extension_period: periodNumber!,
          extension_period_unit: effectiveUnit,
          tds_flag: tds,
          records: picked.map((ref) => ({
            reference_id: ref,
            extension_period_unit: mode === "Both" ? (rowUnits[ref] ?? effectiveUnit) : effectiveUnit,
          })),
        }
      : null;

  const calc = useQuery({
    queryKey: ["calculation", body],
    queryFn: () => calculate(body!),
    enabled: body !== null,
    placeholderData: keepPreviousData,
    retry: false,
  });
  const rows: ReportRow[] = useMemo(
    () =>
      body === null
        ? []
        : (calc.data?.lines ?? []).map((line, i) => ({
            ...line,
            depositor_group: line.depositor_group ?? null,
            id: i + 1,
            report_id: "calculation",
            paidoff_date: null,
            row_version: 1,
            changed_from: null,
          })),
    [calc.data, body],
  );

  const toggle = (ref: string) => setPicked((p) => (p.includes(ref) ? p.filter((r) => r !== ref) : [...p, ref]));

  async function send(): Promise<string | null> {
    if (!body) return null;
    setSending(true);
    try {
      const created = await sendForApproval(body);
      setSent(created.report_id);
      setPicked([]);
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

  // The guided demo: pick seven loans, a 3-month report, and send it.
  const live = useRef({ loans, awaiting, picked, calc: calc.data, sent, send });
  live.current = { loans, awaiting, picked, calc: calc.data, sent, send };
  useDemoTarget("reports", async (command) => {
    if (command !== "makeReport") throw new Error(`Unknown demo command ${command}`);
    const list = await until(
      () => (live.current.loans?.length && live.current.awaiting ? live.current.loans : null),
      "The loans",
    );
    const chosen = list
      .filter((l) => l.status === "Active" && l.row_version === 1 && !live.current.awaiting!.has(l.reference_id))
      .slice(0, 7);
    if (chosen.length < 7) throw new Error("Fewer than seven untouched loans are left. Reset the demo.");
    setSent(null);
    setPicked([]);
    setMode("Monthly");
    setInterest("2");
    setCommission("1");
    setTds(false);
    setPeriod("3");
    for (const loan of chosen) {
      setPicked((p) => [...p, loan.reference_id]);
      await hold(350);
    }
    await until(() => live.current.calc?.lines.length === 7, "The worked-out rows");
    await hold(2200);
    const id = await live.current.send();
    if (!id) throw new Error("The report was not sent.");
    await hold(1500);
  });

  const history = useQuery({
    queryKey: [...approvalsKey, "history", filter],
    queryFn: () => listApprovals(filter === "all" ? undefined : filter),
  });
  const detail = useApproval(openId);

  return (
    <section className="flex h-full min-h-0 flex-col gap-6 overflow-y-auto p-4">
      {canMake ? (
        <div className="flex flex-col gap-3" aria-label="Calculator" role="group">
          <h2 className="text-base font-semibold">Calculator</h2>
          <div className="grid gap-4 lg:grid-cols-[minmax(0,22rem)_minmax(0,1fr)]">
            <div className="flex min-w-0 flex-col gap-2">
              <Input
                type="search"
                placeholder="Search loans by id or name"
                aria-label="Search loans"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
              />
              <ul
                className="max-h-56 overflow-y-auto rounded-md border border-border text-sm"
                aria-label="Loans to choose"
              >
                {matches.map((l: Loan) => (
                  <li key={l.reference_id} className="border-b border-border last:border-b-0">
                    <label className="flex cursor-pointer items-center gap-2 p-2 hover:bg-muted">
                      <input
                        type="checkbox"
                        checked={picked.includes(l.reference_id)}
                        onChange={() => toggle(l.reference_id)}
                        aria-label={`Pick ${l.reference_id}`}
                      />
                      <span className="font-medium">{l.reference_id}</span>
                      <span className="truncate text-muted-foreground">{l.borrower_name}</span>
                    </label>
                  </li>
                ))}
                {matches.length === 0 ? <li className="p-2 text-muted-foreground">No loans match.</li> : null}
              </ul>
              <p className="text-xs text-muted-foreground">
                {picked.length} picked
                {loans && !search ? `, showing the first ${Math.min(SHOWN, loans.length)}. Search to narrow.` : "."}
                {picked.length > 0 ? (
                  <button className="ml-2 underline" onClick={() => setPicked([])}>
                    Clear
                  </button>
                ) : null}
              </p>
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
                  <span className="text-muted-foreground">Interest %</span>
                  <Input
                    type="number"
                    min={0}
                    step="0.1"
                    aria-label="Interest %"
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
                  <span className="text-muted-foreground">Commission %</span>
                  <Input
                    type="number"
                    min={0}
                    step="0.1"
                    aria-label="Commission %"
                    value={commission}
                    onChange={(e) => setCommission(e.target.value)}
                  />
                </label>
                <label className="flex items-center gap-2 text-sm">
                  <input type="checkbox" checked={tds} onChange={(e) => setTds(e.target.checked)} />
                  TDS
                </label>
              </div>

              {mode === "Both" && picked.length > 0 ? (
                <ul className="flex flex-wrap gap-2 text-xs" aria-label="Unit for each loan">
                  {picked.map((ref) => (
                    <li key={ref} className="flex items-center gap-1 rounded-md border border-border px-2 py-1">
                      {ref}
                      <Select
                        className="h-7 w-24"
                        aria-label={`Unit for ${ref}`}
                        value={rowUnits[ref] ?? effectiveUnit}
                        onChange={(e) => setRowUnits((u) => ({ ...u, [ref]: e.target.value as ReportUnit }))}
                      >
                        <option value="months">months</option>
                        <option value="days">days</option>
                      </Select>
                    </li>
                  ))}
                </ul>
              ) : null}

              {problem && picked.length > 0 ? (
                <p role="alert" className="text-sm text-destructive">
                  {problem}
                </p>
              ) : null}
              <div className="flex flex-wrap items-center gap-3">
                <Button
                  disabled={body === null || sending || calc.isPending || calc.isError || rows.length === 0}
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
            <p className="text-sm text-muted-foreground">Pick one or more loans to see each row and the totals.</p>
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
              <Button
                variant="ghost"
                size="sm"
                onClick={() => {
                  setOpenId(null);
                  setPrinting(false);
                }}
              >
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
                onClick={() => setPrinting(true)}
                disabled={!detail.data}
              >
                <Printer /> Print
              </Button>
            </div>
            {detail.data ? (
              <>
                {detail.data.modified_by ? (
                  <p className="text-sm">
                    Modified by {detail.data.modified_by}, {formatWhen(detail.data.modified_at)}
                  </p>
                ) : null}
                <div className="flex max-h-[28rem] min-h-0 flex-col">
                  <ReportTable records={detail.data.records} label={`Rows of ${openId}`} />
                </div>
                {printing ? <ReportPrint report={detail.data} onBack={() => setPrinting(false)} /> : null}
              </>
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
              {history.data?.length === 0 ? (
                <li className="text-sm text-muted-foreground">No {filter === "all" ? "" : filter} reports.</li>
              ) : null}
              {history.data?.map((item) => (
                <li key={item.report_id}>
                  <button
                    onClick={() => setOpenId(item.report_id)}
                    className="flex w-full flex-wrap items-center justify-between gap-2 rounded-md border border-border p-3 text-left text-sm hover:bg-muted"
                  >
                    <span className="font-medium">{item.report_id}</span>
                    <span className="text-xs text-muted-foreground">
                      {MODE_LABEL[item.mode]} · {item.record_count} {item.record_count === 1 ? "loan" : "loans"} ·{" "}
                      {formatDate(item.created_at.slice(0, 10))}
                    </span>
                    <span className={cn("chip", STATUS_CLASS[item.status])}>{STATUS_LABEL[item.status]}</span>
                  </button>
                </li>
              ))}
            </ul>
          </>
        )}
      </div>
    </section>
  );
}
