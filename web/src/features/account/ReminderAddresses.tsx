// The hosted key's reminder emails (lane KEYDUE, Q199): the owner's list of addresses, at most 5. FinHive
// emails them 30, 7 and 2 days before the key's due date and when it is overdue. The client can add their own.
// An address is personal data: it is shown as text, sent in a request body only, and never put in a URL, a
// log or a message of ours.
// Q203: a new address is "waiting for confirmation". FinHive emails it one code; the owner types the code here
// (or sends a new one, or removes the address). No reminder goes to a waiting address.
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import type { KeyReminders } from "@/api/accountSettings";
import { confirmKeyReminder, getKeyReminders, putKeyReminders, resendKeyReminderCode } from "@/api/accountSettings";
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
  const [notice, setNotice] = useState<string | null>(null);
  const [codes, setCodes] = useState<Record<string, string>>({});

  const data = reminders.data;
  if (!data?.available) return null;
  const full = data.addresses.length >= data.max_addresses;

  const waiting = data.waiting ?? [];
  const hours = data.code_valid_hours;

  function mailNotice(mail: string): string | null {
    if (mail === "sent") return `We emailed a code. It works for ${hours} hours.`;
    if (mail === "failed") return "The email could not be sent. Use Send a new code in a minute.";
    if (mail === "not_configured") return "Email is not set up on the server yet, so no code was sent.";
    return null;
  }

  async function run(action: () => Promise<KeyReminders>, after?: () => void) {
    setBusy(true);
    setFailure(null);
    setNotice(null);
    try {
      const next = await action();
      client.setQueryData(reminderKey, next);
      setNotice(mailNotice(next.confirmation_mail));
      after?.();
    } catch (error) {
      setFailure(failureText(error));
    } finally {
      setBusy(false);
    }
  }

  const save = (next: string[]) =>
    run(
      () => putKeyReminders(next),
      () => setDraft(""),
    );
  const confirm = (address: string) =>
    run(
      () => confirmKeyReminder(address, (codes[address] ?? "").trim()),
      () => setCodes((all) => ({ ...all, [address]: "" })),
    );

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
        client&apos;s own address if they should get it too. A new address gets one email with a code: type it here to
        confirm it, and until then it gets no reminder. At most {data.max_addresses}.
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
            <li key={address} className="flex flex-col gap-1 border-t border-border py-1">
              <div className="flex items-center justify-between gap-3">
                <span className="break-all">
                  {address}
                  {waiting.includes(address) ? (
                    <span className="ml-2 text-muted-foreground">waiting for confirmation</span>
                  ) : null}
                </span>
                <span className="flex gap-2">
                  {waiting.includes(address) ? (
                    <Button
                      variant="outline"
                      size="sm"
                      disabled={busy}
                      aria-label={`Send a new code to ${address}`}
                      onClick={() => void run(() => resendKeyReminderCode(address))}
                    >
                      Send a new code
                    </Button>
                  ) : null}
                  <Button
                    variant="outline"
                    size="sm"
                    disabled={busy}
                    aria-label={`Remove ${address}`}
                    onClick={() => void save(data.addresses.filter((a) => a !== address))}
                  >
                    Remove
                  </Button>
                </span>
              </div>
              {waiting.includes(address) ? (
                <form
                  className="flex items-end gap-2"
                  onSubmit={(event) => {
                    event.preventDefault();
                    void confirm(address);
                  }}
                >
                  <label className="flex flex-1 flex-col gap-1 text-sm">
                    Code from the email to {address}
                    <Input
                      autoComplete="off"
                      autoCapitalize="characters"
                      value={codes[address] ?? ""}
                      maxLength={16}
                      onChange={(e) => setCodes((all) => ({ ...all, [address]: e.target.value }))}
                    />
                  </label>
                  <Button
                    type="submit"
                    variant="outline"
                    size="sm"
                    disabled={busy || (codes[address] ?? "").trim().length === 0}
                    aria-label={`Confirm ${address}`}
                  >
                    Confirm
                  </Button>
                </form>
              ) : null}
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
      {notice ? (
        <p role="status" className="text-sm">
          {notice}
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
