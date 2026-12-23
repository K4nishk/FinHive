import { useState, type FormEvent } from "react";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import type { SecurityCreate } from "@/api/types";
import { AMOUNT_PROBLEM, MAX_AMOUNT, wholeNumber } from "@/lib/money";

const today = () => new Date().toISOString().slice(0, 10);
const empty = (): Record<keyof SecurityCreate, string> => ({
  borrower_name: "",
  borrower_group: "",
  depositor_name: "",
  depositor_group: "",
  amount: "",
  giving_date: today(),
  due_period: "6",
  due_date: "",
});

/**
 * "Add New Row" for a ledger is a form, not a blank grid row: a security is not valid until its
 * required fields are set. The server mints the reference id and answers with the saved security.
 */
export function NewSecurityDialog(props: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onCreate: (security: SecurityCreate) => Promise<unknown>;
  busy: boolean;
  /** "security" (the default) or "deposit". */
  noun?: string;
}) {
  const [form, setForm] = useState(empty);
  const [error, setError] = useState<string | null>(null);
  const set = (key: keyof SecurityCreate) => (e: { target: { value: string } }) =>
    setForm((f) => ({ ...f, [key]: e.target.value }));

  async function submit(event: FormEvent) {
    event.preventDefault();
    const amount = wholeNumber(form.amount, 0, MAX_AMOUNT);
    const duePeriod = form.due_period.trim() === "" ? null : wholeNumber(form.due_period, 1, 999);
    if (!form.borrower_name.trim() || !form.borrower_group.trim() || !form.depositor_name.trim()) {
      setError("Borrower, borrower group and depositor are required.");
      return;
    }
    if (amount === null) {
      setError(AMOUNT_PROBLEM);
      return;
    }
    if (form.due_period.trim() !== "" && duePeriod === null) {
      setError("The due period is a whole number of months, 1 to 999.");
      return;
    }
    setError(null);
    try {
      await props.onCreate({
        borrower_name: form.borrower_name,
        borrower_group: form.borrower_group,
        depositor_name: form.depositor_name,
        depositor_group: form.depositor_group.trim() || null,
        amount,
        giving_date: form.giving_date,
        due_period: duePeriod,
        due_date: form.due_date || null,
      });
    } catch {
      return; // the toast has said why; the form keeps what was typed
    }
    setForm(empty());
    props.onOpenChange(false);
  }

  const field = (key: keyof SecurityCreate, text: string, type = "text") => (
    <label className="grid gap-1 text-sm">
      <span className="text-muted-foreground">{text}</span>
      <Input type={type} value={form[key]} onChange={set(key)} />
    </label>
  );

  return (
    <Dialog
      open={props.open}
      onOpenChange={props.onOpenChange}
      title={`New ${props.noun ?? "security"}`}
      description="The reference id is assigned when you save."
    >
      <form onSubmit={submit} className="grid gap-3">
        <div className="grid grid-cols-2 gap-3">
          {field("borrower_name", "Borrower")}
          {field("borrower_group", "Borrower group")}
          {field("depositor_name", "Depositor")}
          {field("depositor_group", "Depositor group (optional)")}
          {field("amount", "Amount (₹, whole rupees)", "number")}
          {field("giving_date", "Giving date", "date")}
          {field("due_period", "Due period (months)", "number")}
          {field("due_date", "Due date (optional)", "date")}
        </div>
        {error ? <p className="text-sm text-destructive">{error}</p> : null}
        <div className="flex justify-end gap-2">
          <Button type="button" variant="outline" onClick={() => props.onOpenChange(false)}>
            Cancel
          </Button>
          <Button type="submit" disabled={props.busy}>
            {props.busy ? "Saving…" : `Save ${props.noun ?? "security"}`}
          </Button>
        </div>
      </form>
    </Dialog>
  );
}
