// The hosted key's reminder emails (lane KEYDUE, Q199): the owner's list of addresses, at most 5. FinHive
// emails them 30, 7 and 2 days before the key's due date and when it is overdue. The client can add their own.
// An address is personal data: it is shown as text, sent in a request body only, and never put in a URL, a
// log or a message of ours.
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { getKeyReminders, putKeyReminders } from "@/api/accountSettings";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { failureText } from "./accountText";

const reminderKey = ["account", "key", "reminders"] as const;

export function ReminderAddresses() {
  const client = useQueryClient();
  const reminders = useQuery({ queryKey: reminderKey, queryFn: getKeyReminders });
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);

  const data = reminders.data;
  if (!data?.available) return null;
  const full = data.addresses.length >= data.max_addresses;

  async function save(next: string[]) {
    setBusy(true);
    setFailure(null);
    try {
      client.setQueryData(reminderKey, await putKeyReminders(next));
      setDraft("");
    } catch (error) {
      setFailure(failureText(error));
    } finally {
      setBusy(false);
    }
  }

  function add(event: FormEvent) {
    event.preventDefault();
    const address = draft.trim();
    if (!address || !data) return;
    if (data.addresses.some((a) => a.toLowerCase() === address.toLowerCase())) {
      setDraft("");
      return; // already on the list
    }
    void save([...data.addresses, address]);
  }

  return (
    <div className="flex flex-col gap-2" data-testid="key-reminders">
      <h3 className="text-sm font-medium">Reminder emails</h3>
      <p className="text-sm text-muted-foreground">
        FinHive emails these addresses 30, 7 and 2 days before the key is due, and once when it is overdue. Add the
        client&apos;s own address if they should get it too. At most {data.max_addresses}.
      </p>
      {!data.email_configured ? (
        <p role="status" className="text-sm">
          Email is not set up on the server yet, so nothing is sent. The banner above still shows.
        </p>
      ) : null}
      {data.addresses.length === 0 ? (
        <p className="text-sm text-muted-foreground">No address yet: no reminder email is sent.</p>
      ) : (
        <ul className="flex flex-col gap-1 text-sm" aria-label="Reminder addresses">
          {data.addresses.map((address) => (
            <li key={address} className="flex items-center justify-between gap-3 border-t border-border py-1">
              <span className="break-all">{address}</span>
              <Button
                variant="outline"
                size="sm"
                disabled={busy}
                aria-label={`Remove ${address}`}
                onClick={() => void save(data.addresses.filter((a) => a !== address))}
              >
                Remove
              </Button>
            </li>
          ))}
        </ul>
      )}
      <form className="flex items-end gap-2" onSubmit={add}>
        <label className="flex flex-1 flex-col gap-1 text-sm">
          Add an address
          <Input
            type="email"
            autoComplete="off"
            value={draft}
            maxLength={254}
            disabled={full}
            onChange={(e) => setDraft(e.target.value)}
          />
        </label>
        <Button type="submit" variant="outline" disabled={busy || full || draft.trim().length === 0}>
          Add
        </Button>
      </form>
      {full ? <p className="text-sm text-muted-foreground">The list is full. Remove one to add another.</p> : null}
      {reminders.isError ? (
        <p role="alert" className="text-sm text-destructive">
          {failureText(reminders.error)}
        </p>
      ) : null}
      {failure ? (
        <p role="alert" className="text-sm text-destructive">
          {failure}
        </p>
      ) : null}
    </div>
  );
}
