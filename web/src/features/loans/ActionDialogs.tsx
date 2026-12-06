// Forms for the two new row actions. Mark paid off always goes to the owner (201 and a report).
// Extend goes to approval as a report for one loan and for several (Q74: 202 for any number).
import { useEffect, useState, type FormEvent } from "react";
import type { ExtendRequest, Loan, PaidOffRequest } from "@/api/types";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { addToDate, todayIso } from "@/lib/dates";
import { parseRate } from "@/lib/money";
import { formatDate } from "@/lib/utils";

export function PaidOffDialog(props: {
  loan: Loan | null;
  onOpenChange: (open: boolean) => void;
  onSubmit: (body: PaidOffRequest) => void;
  busy: boolean;
}) {
  const [date, setDate] = useState(todayIso);
  const [rate, setRate] = useState("2");
  const valid = date !== "" && rate !== "" && Number(rate) >= 0;

  function submit(event: FormEvent) {
    event.preventDefault();
    if (valid) props.onSubmit({ paidoff_date: date, interest_rate: rate, commission_rate: "0", tds_flag: false });
  }

  return (
    <Dialog
      open={props.loan !== null}
      onOpenChange={props.onOpenChange}
      title={`Mark ${props.loan?.reference_id ?? ""} paid off`}
      description="This goes to an owner for approval. The loan stays active until it is approved."
    >
      <form onSubmit={submit} className="grid gap-3">
        <div className="grid grid-cols-2 gap-3">
          <label className="grid gap-1 text-sm">
            <span className="text-muted-foreground">Paid off on</span>
            <Input type="date" value={date} onChange={(e) => setDate(e.target.value)} />
          </label>
          <label className="grid gap-1 text-sm">
            <span className="text-muted-foreground">Interest rate (%)</span>
            <Input type="number" min={0} step="0.1" value={rate} onChange={(e) => setRate(e.target.value)} />
          </label>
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

/** "Loans: 2025_01_001, 2025_01_002, 2025_01_003 and 4 more." The first few ids, so a bulk action never hides what it touches. */
export function loanIdsText(loans: { reference_id: string }[], shown = 5): string {
  const ids = loans
    .slice(0, shown)
    .map((l) => l.reference_id)
    .join(", ");
  return loans.length > shown ? `Loans: ${ids} and ${loans.length - shown} more.` : `Loans: ${ids}.`;
}

export function ExtendDialog(props: {
  loans: Loan[];
  onOpenChange: (open: boolean) => void;
  onSubmit: (terms: Omit<ExtendRequest, "reference_ids">) => void;
  busy: boolean;
  /** The guided demo fills the form with sample input; a person's own use never sets it. */
  preset?: { period: string };
}) {
  const [period, setPeriod] = useState("3");
  const [unit, setUnit] = useState<"months" | "days">("months");
  const [rate, setRate] = useState("2");
  const [tds, setTds] = useState(false);
  const [commission, setCommission] = useState("0"); // always asked, whatever TDS says (Q77)
  const count = props.loans.length;
  const presetPeriod = props.preset?.period;
  useEffect(() => {
    if (count > 0 && presetPeriod) setPeriod(presetPeriod);
  }, [count, presetPeriod]);
  const first = props.loans[0];
  const amount = Number(period);
  // Q101: a loan with no due date is not extended from its giving date. The person sets the due date
  // (the "Due on" cell is editable where it is empty), then extends.
  const undated = props.loans.filter((l) => !l.due_date);
  const valid =
    undated.length === 0 &&
    Number.isInteger(amount) &&
    amount >= 1 &&
    amount <= 3650 &&
    Number(rate) >= 0 &&
    rate !== "" &&
    parseRate(commission) !== null;
  const preview = count === 1 && first?.due_date && valid ? addToDate(first.due_date, amount, unit) : null;

  function submit(event: FormEvent) {
    event.preventDefault();
    if (valid) {
      props.onSubmit({
        extension_period: amount,
        extension_period_unit: unit,
        interest_rate: rate,
        commission_rate: commission,
        tds_flag: tds,
      });
    }
  }

  return (
    <Dialog
      open={count > 0}
      onOpenChange={props.onOpenChange}
      title={count === 1 ? `Extend ${first?.reference_id}` : `Extend ${count} loans`}
      description={`The server decides what happens next: the loans are extended at once, or the request goes to an owner for approval. This page says which, after you send it.${count > 1 ? ` ${loanIdsText(props.loans)}` : ""}`}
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
          <label className="col-span-2 grid gap-1 text-sm">
            <span className="text-muted-foreground">Interest %</span>
            <Input type="number" min={0} step="0.1" value={rate} onChange={(e) => setRate(e.target.value)} />
          </label>
          <label className="col-span-2 grid gap-1 text-sm">
            <span className="text-muted-foreground">Commission %</span>
            <Input
              type="number"
              min={0}
              step="0.1"
              value={commission}
              onChange={(e) => setCommission(e.target.value)}
            />
          </label>
          <label className="col-span-2 flex items-center gap-2 text-sm">
            <input type="checkbox" checked={tds} onChange={(e) => setTds(e.target.checked)} />
            TDS
          </label>
        </div>
        {undated.length > 0 ? (
          <p role="alert" className="text-sm text-destructive">
            Set a due date first.{" "}
            {count === 1
              ? "This loan has no due date. Fill in its Due on cell, then extend it."
              : `${undated.length} of these loans have no due date. ${loanIdsText(undated)} Fill in their Due on cells, or leave them out.`}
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
