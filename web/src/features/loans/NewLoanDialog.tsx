import { useState, type FormEvent } from "react";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import type { LoanCreate } from "@/api/types";

const today = () => new Date().toISOString().slice(0, 10);
const empty = (): Record<keyof LoanCreate, string> => ({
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
 * "Add New Row" for a ledger is a form, not a blank grid row: a loan is not valid until its
 * required fields are set. The server mints the reference id and answers with the saved loan.
 */
export function NewLoanDialog(props: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onCreate: (loan: LoanCreate) => Promise<unknown>;
  busy: boolean;
}) {
  const [form, setForm] = useState(empty);
  const [error, setError] = useState<string | null>(null);
  const set = (key: keyof LoanCreate) => (e: { target: { value: string } }) =>
    setForm((f) => ({ ...f, [key]: e.target.value }));

  async function submit(event: FormEvent) {
    event.preventDefault();
    const amount = Number(form.amount);
    if (!form.borrower_name.trim() || !form.borrower_group.trim() || !form.depositor_name.trim()) {
      setError("Borrower, borrower group and depositor are required.");
      return;
    }
    if (!Number.isInteger(amount) || amount < 0) {
      setError("The amount is whole rupees, zero or more.");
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
        due_period: form.due_period ? Number(form.due_period) : null,
        due_date: form.due_date || null,
      });
    } catch {
      return; // the toast has said why; the form keeps what was typed
    }
    setForm(empty());
    props.onOpenChange(false);
  }

  const field = (key: keyof LoanCreate, text: string, type = "text") => (
    <label className="grid gap-1 text-sm">
      <span className="text-muted-foreground">{text}</span>
      <Input type={type} value={form[key]} onChange={set(key)} />
    </label>
  );

  return (
    <Dialog
      open={props.open}
      onOpenChange={props.onOpenChange}
      title="New loan"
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
            {props.busy ? "Saving…" : "Save loan"}
          </Button>
        </div>
      </form>
    </Dialog>
  );
}
