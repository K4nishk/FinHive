import { useMemo, useRef, useState, type FormEvent } from "react";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { SuggestField } from "@/components/ui/suggest";
import type { Security, SecurityCreate } from "@/api/types";
import { todayIso } from "@/lib/dates";
import { AMOUNT_PROBLEM, MAX_AMOUNT, wholeNumber } from "@/lib/money";
import { knownOf, type Party } from "./knownNames";

type Form = Record<Exclude<keyof SecurityCreate, "giving_date">, string> & {
  /** null until a person changes it: today, also in a page left open overnight. */
  giving_date: string | null;
};
const EMPTY: Form = {
  borrower_name: "",
  borrower_group: "",
  depositor_name: "",
  depositor_group: "",
  amount: "",
  giving_date: null,
  due_period: "6",
  due_date: "",
};
const NO_ROWS: Security[] = [];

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
  /** The rows whose names and groups are suggested. */
  rows?: Security[];
}) {
  const { rows = NO_ROWS } = props;
  const noun = props.noun ?? "security";
  const [form, setForm] = useState(EMPTY);
  /** The groups a person typed or picked themselves: a name never writes over one. */
  const [ownGroup, setOwnGroup] = useState<Record<Party, boolean>>({ borrower: false, depositor: false });
  /** The borrower group kept from the entry before, for a borrower who is not known yet. */
  const [keptGroup, setKeptGroup] = useState("");
  const [error, setError] = useState<string | null>(null);
  const borrowerBox = useRef<HTMLInputElement>(null);
  const known = useMemo(() => ({ borrower: knownOf(rows, "borrower"), depositor: knownOf(rows, "depositor") }), [rows]);
  const giving = form.giving_date ?? todayIso();

  function setName(party: Party, name: string) {
    const group = known[party].groupOf(name) ?? (party === "borrower" ? keptGroup : "");
    setForm((f) => ({
      ...f,
      [`${party}_name`]: name,
      [`${party}_group`]: ownGroup[party] ? f[`${party}_group`] : group,
    }));
  }

  function setGroup(party: Party, group: string) {
    setOwnGroup((own) => ({ ...own, [party]: group.trim() !== "" }));
    setForm((f) => ({ ...f, [`${party}_group`]: group }));
  }

  function restart(next: Form) {
    setForm(next);
    setKeptGroup(next.borrower_group);
    setOwnGroup({ borrower: false, depositor: false });
  }

  function onOpenChange(open: boolean) {
    // What was typed stays for the next time; a group and a date that were only kept do not.
    if (!open && !form.borrower_name.trim() && !form.depositor_name.trim() && !form.amount) restart(EMPTY);
    if (!open) setError(null);
    props.onOpenChange(open);
  }

  async function save(another: boolean) {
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
        giving_date: giving,
        due_period: duePeriod,
        due_date: form.due_date || null,
      });
    } catch {
      return; // the toast has said why; the form keeps what was typed
    }
    if (another) {
      restart({ ...EMPTY, borrower_group: form.borrower_group, giving_date: giving, due_period: form.due_period });
      borrowerBox.current?.focus();
    } else {
      restart(EMPTY);
      props.onOpenChange(false);
    }
  }

  const party = (who: Party, name: string, group: string) => (
    <>
      <SuggestField
        ref={who === "borrower" ? borrowerBox : undefined}
        label={name}
        className="person-name"
        value={form[`${who}_name`]}
        known={known[who].names}
        onChange={(text) => setName(who, text)}
      />
      <SuggestField
        label={group}
        value={form[`${who}_group`]}
        known={known[who].groups}
        onChange={(text) => setGroup(who, text)}
      />
    </>
  );
  const field = (key: "amount" | "giving_date" | "due_period" | "due_date", text: string, type: string) => (
    <label className="grid gap-1 text-sm">
      <span className="text-muted-foreground">{text}</span>
      <Input
        type={type}
        value={key === "giving_date" ? giving : form[key]}
        onChange={(e) => {
          const { value } = e.target;
          setForm((f) => ({ ...f, [key]: value }));
        }}
      />
    </label>
  );

  return (
    <Dialog
      open={props.open}
      onOpenChange={onOpenChange}
      title={`New ${noun}`}
      description="The reference id is assigned when you save."
    >
      <form
        onSubmit={(event: FormEvent) => {
          event.preventDefault();
          if (!props.busy) void save(false);
        }}
        className="grid gap-3"
      >
        <div className="grid grid-cols-2 gap-3">
          {party("borrower", "Borrower", "Borrower group")}
          {party("depositor", "Depositor", "Depositor group (optional)")}
          {field("amount", "Amount (₹, whole rupees)", "number")}
          {field("giving_date", "Giving date", "date")}
          {field("due_period", "Due period (months)", "number")}
          {field("due_date", "Due date (optional)", "date")}
        </div>
        {error ? <p className="text-sm text-destructive">{error}</p> : null}
        <div className="flex flex-wrap justify-end gap-2">
          <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button
            type="button"
            variant="outline"
            disabled={props.busy}
            title="Keeps the borrower group, the giving date and the due period"
            onClick={(e) => {
              if (e.currentTarget.form!.reportValidity()) void save(true);
            }}
          >
            Save and add another
          </Button>
          <Button type="submit" disabled={props.busy}>
            {props.busy ? "Saving…" : `Save ${noun}`}
          </Button>
        </div>
      </form>
    </Dialog>
  );
}
