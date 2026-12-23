// Extending a deposit: the new giving date is the old due date, applied at once. It asks no rate:
// a rate belongs to the report an extension raises, and the Deposits list has no reports yet.
import { useState, type FormEvent } from "react";
import type { DepositExtend, Security } from "@/api/types";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { addToDate } from "@/lib/dates";
import { wholeNumber } from "@/lib/money";
import { formatDate } from "@/lib/utils";

export function DepositExtendDialog(props: {
  deposit: Security | null;
  onOpenChange: (open: boolean) => void;
  onSubmit: (body: DepositExtend) => void;
  busy: boolean;
}) {
  const [period, setPeriod] = useState("3");
  const [unit, setUnit] = useState<"months" | "days">("months");
  const due = props.deposit?.due_date ?? null;
  const amount = wholeNumber(period, 1, 3650); // the API: a whole number, 1 to 3650
  const valid = due !== null && amount !== null;

  function submit(event: FormEvent) {
    event.preventDefault();
    if (valid) props.onSubmit({ extension_period: amount, extension_period_unit: unit });
  }

  return (
    <Dialog
      open={props.deposit !== null}
      onOpenChange={props.onOpenChange}
      title={`Extend ${props.deposit?.reference_id ?? ""}`}
      description="The new term starts on the current due date and is saved at once."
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
        </div>
        <p className="text-sm text-muted-foreground">
          {due === null
            ? "This deposit has no due date. Set one in the Due on column first."
            : amount === null
              ? "Enter a whole number, 1 to 3650."
              : `New due date: ${formatDate(addToDate(due, amount, unit))}`}
        </p>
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
