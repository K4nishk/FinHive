// Forms for the two new row actions. Mark paid off always goes to the owner (201 and a report).
// Extend goes to approval as a report for one security and for several (Q74: 202 for any number).
import { useEffect, useId, useState, type FormEvent } from "react";
import type { ExtendRequest, Security, PaidOffRequest } from "@/api/types";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { addToDate, todayIso } from "@/lib/dates";
import { rateProblem, rateToSend, wholeNumber } from "@/lib/money";
import { formatDate } from "@/lib/utils";

/** A rate box. "any" keeps the browser's own check from refusing 2.25 (the API takes two decimals); `rateProblem` states the limits. */
function RateField(props: {
  label: string;
  kind: "interest" | "commission";
  value: string;
  onChange: (value: string) => void;
  className?: string;
}) {
  const problem = rateProblem(props.value, props.kind);
  const messageId = useId();
  return (
    <div className={`grid gap-1 text-sm ${props.className ?? ""}`}>
      <label className="grid gap-1">
        <span className="text-muted-foreground">{props.label}</span>
        <Input
          type="number"
          min={0}
          max={100}
          step="any"
          value={props.value}
          aria-invalid={problem !== null}
          aria-describedby={problem ? messageId : undefined}
          onChange={(e) => props.onChange(e.target.value)}
        />
      </label>
      {problem ? (
        <span id={messageId} className="text-xs text-destructive">
          {problem}
        </span>
      ) : null}
    </div>
  );
}

export function PaidOffDialog(props: {
  security: Security | null;
  onOpenChange: (open: boolean) => void;
  onSubmit: (body: PaidOffRequest) => void;
  busy: boolean;
}) {
  const [date, setDate] = useState(todayIso);
  const [rate, setRate] = useState(""); // no default: the person types the annual rate (Q115)
  const valid = date !== "" && rateProblem(rate, "interest") === null;

  function submit(event: FormEvent) {
    event.preventDefault();
    if (valid)
      props.onSubmit({ paidoff_date: date, interest_rate: rateToSend(rate)!, commission_rate: "0", tds_flag: false });
  }

  return (
    <Dialog
      open={props.security !== null}
      onOpenChange={props.onOpenChange}
      title={`Mark ${props.security?.reference_id ?? ""} paid off`}
      description="This goes to an owner for approval. Nothing changes until it is approved."
    >
      <form onSubmit={submit} className="grid gap-3">
        <div className="grid grid-cols-2 gap-3">
          <label className="grid gap-1 text-sm">
            <span className="text-muted-foreground">Paid off on</span>
            <Input type="date" value={date} onChange={(e) => setDate(e.target.value)} />
          </label>
          <RateField label="Annual Interest Rate (%)" kind="interest" value={rate} onChange={setRate} />
        </div>
        <div className="flex justify-end gap-2">
          <Button type="button" variant="outline" onClick={() => props.onOpenChange(false)}>
            Cancel
          </Button>
          <Button type="submit" disabled={!valid || props.busy}>
            Send for approval
          </Button>
        </div>
      </form>
    </Dialog>
  );
}

/** "Securities: 2025_01_001, 2025_01_002, 2025_01_003 and 4 more." The first few ids, so a bulk action never hides what it touches. */
export function securityIdsText(securities: { reference_id: string }[], shown = 5, nouns = "securities"): string {
  const label = nouns[0]!.toUpperCase() + nouns.slice(1);
  const ids = securities
    .slice(0, shown)
    .map((l) => l.reference_id)
    .join(", ");
  return securities.length > shown ? `${label}: ${ids} and ${securities.length - shown} more.` : `${label}: ${ids}.`;
}

export function ExtendDialog(props: {
  securities: Security[];
  onOpenChange: (open: boolean) => void;
  onSubmit: (terms: Omit<ExtendRequest, "reference_ids">) => void;
  busy: boolean;
  /** The guided demo fills the form with sample input; a person's own use never sets it. */
  preset?: { period: string };
  noun?: string;
  nouns?: string;
}) {
  const { noun = "security", nouns = "securities" } = props;
  const [period, setPeriod] = useState("3");
  const [unit, setUnit] = useState<"months" | "days">("months");
  const [rate, setRate] = useState(""); // no default: the person types the annual rates (Q115)
  const [tds, setTds] = useState(false);
  const [commission, setCommission] = useState(""); // always asked, whatever TDS says (Q77)
  const count = props.securities.length;
  const presetPeriod = props.preset?.period;
  useEffect(() => {
    if (count > 0 && presetPeriod) setPeriod(presetPeriod);
  }, [count, presetPeriod]);
  const first = props.securities[0];
  const amount = wholeNumber(period, 1, 3650); // the API: a whole number, 1 to 3650
  // Q101: a security with no due date is not extended from its giving date. The person sets the due date
  // (the "Due on" cell is editable where it is empty), then extends.
  const undated = props.securities.filter((l) => !l.due_date);
  const valid =
    undated.length === 0 &&
    amount !== null &&
    rateProblem(rate, "interest") === null &&
    rateProblem(commission, "commission") === null;
  const preview = count === 1 && first?.due_date && valid ? addToDate(first.due_date, amount, unit) : null;

  function submit(event: FormEvent) {
    event.preventDefault();
    if (valid) {
      props.onSubmit({
        extension_period: amount,
        extension_period_unit: unit,
        interest_rate: rateToSend(rate)!,
        commission_rate: rateToSend(commission)!,
        tds_flag: tds,
      });
    }
  }

  return (
    <Dialog
      open={count > 0}
      onOpenChange={props.onOpenChange}
      title={count === 1 ? `Extend ${first?.reference_id}` : `Extend ${count} ${nouns}`}
      description={`${nouns === "deposits" ? "This goes to an owner for approval. The due dates move only after it is approved." : `The server decides what happens next: the ${nouns} are extended at once, or the request goes to an owner for approval. This page says which, after you send it.`}${count > 1 ? ` ${securityIdsText(props.securities, 5, nouns)}` : ""}`}
    >
      <form onSubmit={submit} className="grid gap-3">
        <div className="grid grid-cols-2 gap-3">
          <label className="grid gap-1 text-sm">
            <span className="text-muted-foreground">Extend by</span>
            <Input type="number" min={1} max={3650} value={period} onChange={(e) => setPeriod(e.target.value)} />
          </label>
          <label className="grid gap-1 text-sm">
            <span className="text-muted-foreground">Unit</span>
            <Select value={unit} onChange={(e) => setUnit(e.target.value as "months" | "days")}>
              <option value="months">Months</option>
              <option value="days">Days</option>
            </Select>
          </label>
          <RateField
            className="col-span-2"
            label="Annual Interest Rate (%)"
            kind="interest"
            value={rate}
            onChange={setRate}
          />
          <RateField
            className="col-span-2"
            label="Annual Commission Rate (%)"
            kind="commission"
            value={commission}
            onChange={setCommission}
          />
          <label className="col-span-2 flex items-center gap-2 text-sm">
            <input type="checkbox" checked={tds} onChange={(e) => setTds(e.target.checked)} />
            TDS
          </label>
        </div>
        {undated.length > 0 ? (
          <p role="alert" className="text-sm text-destructive">
            Set a due date first.{" "}
            {count === 1
              ? `This ${noun} has no due date. Fill in its Due on cell, then extend it.`
              : `${undated.length} of these ${nouns} have no due date. ${securityIdsText(undated, 5, nouns)} Fill in their Due on cells, or leave them out.`}
          </p>
        ) : null}
        {preview ? <p className="text-sm text-muted-foreground">New due date: {formatDate(preview)}</p> : null}
        <div className="flex justify-end gap-2">
          <Button type="button" variant="outline" onClick={() => props.onOpenChange(false)}>
            Cancel
          </Button>
          <Button type="submit" disabled={!valid || props.busy}>
            Extend
          </Button>
        </div>
      </form>
    </Dialog>
  );
}
