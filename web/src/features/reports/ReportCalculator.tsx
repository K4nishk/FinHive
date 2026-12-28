// The report calculator (rule 13, Q72), for the Securities or the Deposits list (Q211). It picks the active
// rows by filter, or takes the rows ticked on a list, works every row and the totals out with
// POST /api/calculations (nothing is stored), and lets the person untick rows and choose a unit per row in
// Both mode. Send for approval makes a pending report (POST /api/reports). The Reports tab shows it with
// the filters; the Securities and Deposits tabs show it in a window (ReportDialog) for the rows chosen there.
import { keepPreviousData, useQuery, useQueryClient } from "@tanstack/react-query";
import { Send } from "lucide-react";
import { useMemo, useRef, useState } from "react";
import { toast } from "sonner";
import { getApproval } from "@/api/approvals";
import { ApiError } from "@/api/client";
import { calculate, sendForApproval } from "@/api/reports";
import type { CalculatorBody, ReportList, ReportRow, ReportSetup, ReportUnit, RowOverride } from "@/api/types";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { hold, until, useDemoTarget } from "@/demo/bus";
import { approvalsKey } from "@/features/approvals/useApprovals";
import { countOf, ledgerOf, type PickedRows } from "@/features/securities/ledger";
import { rateProblem, rateToSend, wholeNumber, yearlyRate } from "@/lib/money";
import { cn } from "@/lib/utils";
import { ReportTable } from "./ReportTable";
import { SetupBar } from "./SetupBar";
import { UNITS } from "./reportColumns";

type Mode = CalculatorBody["mode"];
const MAX_ROWS = 2000; // the API's cap on one report
const MODES = [
  ["Monthly", "Monthly"],
  ["Daily", "Daily"],
  ["Both", "Both"],
] as const;
const COMMISSION_PER = [
  ["month", "a month"],
  ["year", "a year"],
] as const;
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
/** The period a deposits report starts from, in each unit. */
const DEPOSIT_PERIOD: Record<ReportUnit, string> = { days: "90", months: "3" };
/** A field's name keeps two lines of room, so the boxes under it stay in one row. */
const FIELD_NAME = "flex min-h-10 items-end text-muted-foreground";

export function ReportCalculator({
  onOpenApprovals,
  picked = null,
  onSent,
  onCancel,
}: {
  onOpenApprovals?: () => void;
  /** Rows chosen on a list. They stand in for the filters: there is no list and nothing to filter. */
  picked?: PickedRows | null;
  onSent?: () => void;
  onCancel?: () => void;
}) {
  const client = useQueryClient();

  const [list, setList] = useState<ReportList>(picked?.list ?? "securities");
  const words = ledgerOf(list);
  const deposits = list === "deposits";
  const tickedIds = picked?.ids ?? null;
  const fixed = picked !== null;

  // The calculator's inputs. Text stays text until it is checked.
  const [borrower, setBorrower] = useState("");
  const [borrowerGroup, setBorrowerGroup] = useState("");
  const [depositor, setDepositor] = useState("");
  const [depositorGroup, setDepositorGroup] = useState("");
  const [dueMonths, setDueMonths] = useState<number[]>([]);
  const [allSecurities, setAllSecurities] = useState(false);
  // A deposits report is by the day (the owner's rule of 2026-12-23), so that is where it starts.
  const [mode, setMode] = useState<Mode>(deposits ? "Daily" : "Monthly");
  const [interest, setInterest] = useState(""); // no default (Q115): the person types the rates, or chooses a saved setup (Q239)
  const [tds, setTds] = useState(false);
  const [commission, setCommission] = useState("");
  const [commissionPer, setCommissionPer] = useState<"month" | "year">("month"); // deposits only
  const [period, setPeriod] = useState(deposits ? "90" : "3");
  const [unit, setUnit] = useState<ReportUnit>("months");
  const [rowUnits, setRowUnits] = useState<Record<string, ReportUnit>>({});
  const [left, setLeft] = useState<string[]>([]); // reference ids the person unticked
  const [sending, setSending] = useState(false);
  const [sent, setSent] = useState<string | null>(null);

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
  const monthly = deposits && commissionPer === "month";
  const commissionSent = monthly ? yearlyRate(commission) : rateToSend(commission);
  const commissionProblem = !monthly
    ? rateProblem(commission, "commission")
    : commission.trim() === ""
      ? "Enter the commission rate."
      : commissionSent === null
        ? "Commission rate a month must be a number with at most two decimals, and at most 100% over a year."
        : null;
  const effectiveUnit: ReportUnit = mode === "Monthly" ? "months" : mode === "Daily" ? "days" : unit;
  const problems = [periodProblem, interestProblem, commissionProblem].filter((p): p is string => p !== null);

  /** Mode and Unit say the same thing: Daily is days, Monthly is months, Both starts from the unit on screen. */
  function chooseUnit(next: ReportUnit) {
    if (next !== effectiveUnit && deposits && period === DEPOSIT_PERIOD[effectiveUnit]) setPeriod(DEPOSIT_PERIOD[next]);
    setUnit(next);
    setRowUnits({}); // the box above speaks for every row; a row that differs is chosen after it
  }
  function chooseMode(next: Mode) {
    chooseUnit(next === "Both" ? effectiveUnit : next === "Daily" ? "days" : "months");
    setMode(next);
  }

  /** Every input as the setup has it. The rows and who they are for stay as chosen. */
  function applySetup(setup: ReportSetup) {
    setMode(setup.mode);
    setUnit(setup.unit);
    setRowUnits({});
    setInterest(setup.interest_rate);
    setCommission(setup.commission_rate);
    setCommissionPer(setup.commission_per === "month" ? "month" : "year");
    setPeriod(String(setup.period));
    setTds(setup.tds ?? false);
  }

  /** A security's own unit in Both mode, when it differs from the one chosen above. */
  const overrides: RowOverride[] =
    mode === "Both"
      ? Object.entries(rowUnits)
          .filter(([, u]) => u !== effectiveUnit)
          .map(([reference_id, u]) => ({ reference_id, extension_period_unit: u }))
          .sort((a, b) => a.reference_id.localeCompare(b.reference_id))
      : [];

  const body: CalculatorBody | null =
    (tickedIds !== null || hasFilter || allSecurities) && problems.length === 0
      ? {
          list_name: list,
          mode,
          interest_rate: rateToSend(interest)!,
          commission_rate: commissionSent!,
          extension_period: periodNumber!,
          extension_period_unit: effectiveUnit,
          tds_flag: tds,
          ...(tickedIds !== null ? { reference_ids: tickedIds } : { filters: hasFilter ? filters : {} }),
          overrides,
        }
      : null;

  const calc = useQuery({
    queryKey: ["calculation", body],
    queryFn: () => calculate(body!),
    enabled: body !== null,
    // While a new figure is on its way the last ones stay, but never the other list's.
    placeholderData: (previous, query) =>
      (query?.queryKey[1] as CalculatorBody | null | undefined)?.list_name === list
        ? keepPreviousData(previous)
        : undefined,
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

  // A ticked row that is gone or paid off since is not worked out: say so rather than drop it silently.
  const missing = tickedIds !== null && calc.isSuccess && !calc.isPlaceholderData ? tickedIds.length - lines.length : 0;

  function chooseList(next: ReportList) {
    if (next === list) return;
    setList(next);
    setMode(next === "deposits" ? "Daily" : "Monthly");
    setPeriod(next === "deposits" ? "90" : "3");
    setCommission(""); // its box means a monthly rate on one list and a yearly one on the other
    setLeft([]);
    setRowUnits({});
    setSent(null);
  }

  const toggleLeft = (ref: string) => setLeft((l) => (l.includes(ref) ? l.filter((r) => r !== ref) : [...l, ref]));
  const toggleMonth = (month: number) =>
    setDueMonths((m) => (m.includes(month) ? m.filter((x) => x !== month) : [...m, month]));

  async function send(only?: string[]): Promise<string | null> {
    if (!body) return null;
    const chosen = only ?? included.map((l) => l.reference_id);
    setSending(true);
    try {
      const { filters: _filters, reference_ids: _ids, overrides: _overrides, ...inputs } = body; // eslint-disable-line @typescript-eslint/no-unused-vars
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
      onSent?.();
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
    __API_MOCK__ && !fixed
      ? async (command) => {
          if (command !== "makeReport") throw new Error(`Unknown demo command ${command}`);
          const pending = await import("@/api/approvals").then((m) => m.listApprovals("pending"));
          const taken = new Set(
            (await Promise.all(pending.map((p) => getApproval(p.report_id)))).flatMap((d) =>
              d.records.flatMap((r) => (r.reference_id ? [r.reference_id] : [])),
            ),
          );
          chooseList("securities");
          setSent(null);
          setLeft([]);
          chooseMode("Monthly");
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

  return (
    <div className="flex flex-col gap-3" aria-label="Calculator" role="group">
      <div className="flex flex-wrap items-center gap-3">
        {fixed ? null : (
          <>
            <h2 className="text-base font-semibold">Calculator</h2>
            <div className="flex gap-1" role="group" aria-label="Report on">
              {(["securities", "deposits"] as const).map((l) => (
                <Button
                  key={l}
                  size="sm"
                  variant={list === l ? "default" : "outline"}
                  aria-pressed={list === l}
                  onClick={() => chooseList(l)}
                >
                  {l === "securities" ? "Securities" : "Deposits"}
                </Button>
              ))}
            </div>
          </>
        )}
        <p className="text-sm text-muted-foreground">
          {deposits
            ? "CHQ = Interest - TDS. Balance = Interest - Commission. Whole rupees. No due date moves."
            : "Approval moves the due dates."}
        </p>
      </div>
      <div className={cn("grid gap-4", fixed ? "" : "lg:grid-cols-[minmax(0,22rem)_minmax(0,1fr)]")}>
        {fixed ? (
          missing > 0 ? (
            <p role="alert" className="text-sm text-destructive">
              {countOf(missing, list)} of them can no longer be reported on (deleted or paid off).
            </p>
          ) : null
        ) : (
          <div className="flex min-w-0 flex-col gap-2">
            <p className="text-sm text-muted-foreground">
              Choose {words.nouns}: every active {words.noun} that matches.
            </p>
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
              All active {words.nouns}
            </label>
          </div>
        )}

        <div className="flex min-w-0 flex-col gap-3">
          <SetupBar
            key={list}
            inputs={
              problems.length === 0
                ? {
                    list_name: list,
                    mode,
                    interest_rate: rateToSend(interest)!,
                    commission_rate: rateToSend(commission)!,
                    commission_per: monthly ? "month" : "year",
                    period: periodNumber!,
                    unit: effectiveUnit,
                    tds,
                  }
                : null
            }
            list={list}
            onChoose={applySetup}
          />
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
            <label className="grid content-start gap-1 text-sm">
              <span className={FIELD_NAME}>Mode</span>
              <Select label="Mode" value={mode} onChange={chooseMode} options={MODES} />
            </label>
            <label className="grid content-start gap-1 text-sm">
              <span className={FIELD_NAME}>Annual Interest Rate (%)</span>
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
            <label className="grid content-start gap-1 text-sm">
              <span className={FIELD_NAME}>Period (1 to 999)</span>
              <Input
                type="number"
                min={1}
                max={999}
                aria-label="Period"
                value={period}
                onChange={(e) => setPeriod(e.target.value)}
              />
            </label>
            <label className="grid content-start gap-1 text-sm">
              <span className={FIELD_NAME}>Unit</span>
              <Select
                label="Unit"
                value={effectiveUnit}
                onChange={(next) => {
                  chooseUnit(next);
                  if (mode !== "Both") setMode(next === "days" ? "Daily" : "Monthly");
                }}
                options={UNITS}
              />
            </label>
            <label className="grid content-start gap-1 text-sm">
              <span className={FIELD_NAME}>{deposits ? "Commission Rate (%)" : "Annual Commission Rate (%)"}</span>
              <Input
                type="number"
                min={0}
                max={100}
                step="any"
                aria-label={deposits ? "Commission Rate (%)" : "Annual Commission Rate (%)"}
                value={commission}
                onChange={(e) => setCommission(e.target.value)}
              />
              {monthly && commissionSent !== null ? (
                <span className="text-xs text-muted-foreground">= {commissionSent}% a year</span>
              ) : null}
            </label>
            {deposits ? (
              <label className="grid content-start gap-1 text-sm">
                <span className={FIELD_NAME}>Commission is</span>
                <Select
                  label="Commission is"
                  value={commissionPer}
                  onChange={setCommissionPer}
                  options={COMMISSION_PER}
                />
              </label>
            ) : null}
            <label className="flex h-9 items-center gap-2 self-start text-sm sm:mt-11">
              <input type="checkbox" checked={tds} onChange={(e) => setTds(e.target.checked)} />
              TDS
            </label>
          </div>

          {lines.length > 0 ? (
            <ul
              className="max-h-48 overflow-y-auto rounded-md border border-border text-sm"
              aria-label={`${deposits ? "Deposits" : "Securities"} in this report`}
            >
              {lines.map((l) => (
                <li key={l.reference_id} className="flex items-center gap-2 border-b border-border p-2 last:border-b-0">
                  <label className="flex min-w-0 flex-1 cursor-pointer items-center gap-2">
                    <input
                      type="checkbox"
                      checked={!left.includes(l.reference_id)}
                      onChange={() => toggleLeft(l.reference_id)}
                      aria-label={`Include ${l.reference_id}`}
                    />
                    <span className="font-medium">{l.reference_id}</span>
                    <span className="person-name truncate text-muted-foreground">{l.borrower_name}</span>
                  </label>
                  {mode === "Both" ? (
                    <Select
                      className="h-7 w-28"
                      label={`Unit for ${l.reference_id}`}
                      value={rowUnits[l.reference_id] ?? effectiveUnit}
                      onChange={(next) => setRowUnits((u) => ({ ...u, [l.reference_id]: next }))}
                      options={UNITS}
                    />
                  ) : null}
                </li>
              ))}
            </ul>
          ) : null}

          {tickedIds !== null || hasFilter || allSecurities
            ? problems.map((problem) => (
                <p key={problem} role="alert" className="text-sm text-destructive">
                  {problem}
                </p>
              ))
            : null}
          {tooMany ? (
            <p role="alert" className="text-sm text-destructive">
              A report holds at most {MAX_ROWS} {words.nouns}. Narrow the choice.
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
              disabled={body === null || sending || calc.isPending || calc.isError || included.length === 0 || tooMany}
              onClick={() => void send()}
            >
              <Send /> Send for approval
            </Button>
            {onCancel ? (
              <Button variant="outline" onClick={onCancel}>
                Cancel
              </Button>
            ) : null}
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
        <div className={cn("flex min-h-0 flex-col", deposits ? "max-h-[40rem]" : "max-h-96")}>
          <ReportTable records={rows} list={list} label="Calculated rows" />
        </div>
      ) : (
        <p className="text-sm text-muted-foreground">
          {tickedIds !== null
            ? "Enter the rates to see each row and the totals."
            : `Choose ${words.nouns} by borrower, depositor, group or due month to see each row and the totals.`}
        </p>
      )}
    </div>
  );
}
