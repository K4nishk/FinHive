// Account settings (lane W-ACCT, Q145): three sections, reached from "Account settings" in the top bar.
//
// 1. Your password (every role): FinHive makes a new password. Local sign-in: it waits until you say
//    you saved it and sign in with it once (Q136). Supabase (Q230): it starts when you click Done.
// 2. My team (owner): add a member, switch one off or on (Q226), and an immediate password reset (Q153).
// 3. Encryption key (owner): its status and banner, "Rotate now" and "Download key backup" (Q139-Q151).
//
// A new password or passphrase is held in this page's state only while its dialog is open. So is the
// current password, and only with Supabase sign-in.
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState, type FormEvent } from "react";
import {
  addMember,
  changeMyPassword,
  confirmKeyBackupSaved,
  confirmPasswordSaved,
  exportKeyBackup,
  getAccount,
  getKeyStatus,
  getTeam,
  resetMemberPassword,
  rotateKey,
  setMemberActive,
  type NewMemberRole,
  type PasswordKind,
  type TeamMember,
} from "@/api/accountSettings";
import type { Role } from "@/api/types";
import { signOut } from "@/auth/session";
import { KeyPlaceSection } from "@/features/key/KeyPlaceSection";
import { clearNewKeyBackup } from "@/features/key/newKeyFlag";
import { saveFile } from "@/features/key/saveFile";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { cn, formatDate, formatWhen } from "@/lib/utils";
import {
  backupBanner,
  countdownText,
  failureText,
  keyBanner,
  ROTATED_NOTICE,
  ROTATION_GUIDE_URL,
  savedFailureText,
  SUPABASE_GUIDE_URL,
  type Banner,
} from "./accountText";
import { AddMemberDialog } from "./AddMemberDialog";
import { PasswordCheckDialog } from "./PasswordCheckDialog";
import { ReminderAddresses } from "./ReminderAddresses";
import { TextSize } from "@/features/settings/TextSize";
import { AskKeySection, LockDownSection, SecurityRecord } from "./SecuritySections";
import { ShowOnceDialog } from "./ShowOnceDialog";

export const accountKeys = {
  me: ["account"] as const,
  team: ["account", "team"] as const,
  key: ["account", "key"] as const,
};

export function AccountSettings({ role }: { role: Role }) {
  return (
    <section className="flex h-full min-h-0 flex-col gap-8 overflow-y-auto p-4" aria-label="Account settings">
      <h1 className="text-lg font-semibold">Account settings</h1>
      <TextSize />
      <YourPassword />
      {role === "owner" ? <TeamPasswords /> : null}
      {role === "owner" ? <EncryptionKey /> : null}
      {role === "owner" ? <KeyPlaceSection /> : null}
      {role === "owner" ? <AskKeySection /> : null}
      {role === "owner" ? <SecurityRecord /> : null}
      {role === "owner" ? <LockDownSection /> : null}
    </section>
  );
}

function Heading({ children }: { children: string }) {
  return <h2 className="text-base font-semibold">{children}</h2>;
}

function Failure({ text }: { text: string | null }) {
  return text ? (
    <p role="alert" className="text-sm text-destructive">
      {text}
    </p>
  ) : null;
}

export function BannerLine({ banner }: { banner: Banner }) {
  return (
    <p
      role="status"
      className={cn(
        "rounded-md border px-3 py-2 text-sm",
        banner.tone === "warning" ? "border-destructive text-destructive" : "border-border bg-muted",
      )}
    >
      {banner.text}
      {banner.guide ? (
        <>
          {" "}
          <a className="underline" href={ROTATION_GUIDE_URL} target="_blank" rel="noopener noreferrer">
            How key rotation works
          </a>
        </>
      ) : null}
    </p>
  );
}

function KindChoice({
  kind,
  onChange,
  name,
}: {
  kind: PasswordKind;
  onChange: (k: PasswordKind) => void;
  name: string;
}) {
  return (
    <fieldset className="flex flex-col gap-2 text-sm">
      <legend className="mb-1 text-sm font-medium">Kind of password</legend>
      <label className="flex items-center gap-2">
        <input type="radio" name={name} checked={kind === "words"} onChange={() => onChange("words")} />5 words (easier
        to type)
      </label>
      <label className="flex items-center gap-2">
        <input type="radio" name={name} checked={kind === "random"} onChange={() => onChange("random")} />
        24 random characters
      </label>
    </fieldset>
  );
}

// ---- 1. Your password ------------------------------------------------------------------------------

export function YourPassword() {
  const client = useQueryClient();
  const me = useQuery({ queryKey: accountKeys.me, queryFn: getAccount });
  const [current, setCurrent] = useState("");
  const [kind, setKind] = useState<PasswordKind>("words");
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const [made, setMade] = useState<{ password: string; supabase: boolean } | null>(null);
  const [saved, setSaved] = useState(false);
  const [saving, setSaving] = useState(false);
  // Supabase only: the current password, kept while the new one's dialog is open.
  const held = useRef<string | null>(null);
  useEffect(
    () => () => {
      held.current = null;
    },
    [],
  );
  const [outcome, setOutcome] = useState<"confirmed" | "dropped" | null>(null);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setFailure(null);
    setOutcome(null);
    try {
      // Who keeps the passwords decides what Done does, so it must be known first.
      const account = me.data ?? (await getAccount());
      const supabase = account.sign_in === "supabase";
      const answer = await changeMyPassword(current, kind);
      held.current = supabase ? current : null;
      setMade({ password: answer.password, supabase });
      setSaved(false);
    } catch (error) {
      setFailure(failureText(error));
    } finally {
      setCurrent(""); // never kept after the request
      setBusy(false);
    }
  }

  function close() {
    if (saving) return; // the change is on its way: its answer closes the dialog
    held.current = null;
    setMade(null);
    setOutcome("dropped");
  }

  async function doneAtSupabase(newPassword: string) {
    const currentPassword = held.current;
    if (currentPassword === null) return;
    held.current = null;
    setSaving(true);
    try {
      await confirmPasswordSaved({ current_password: currentPassword, new_password: newPassword });
      setMade(null);
      await signOut("Sign in with your new password."); // every session of this person has ended
    } catch (error) {
      setMade(null);
      setFailure(savedFailureText(error));
    } finally {
      setSaving(false);
    }
  }

  async function done() {
    if (made?.supabase) return doneAtSupabase(made.password);
    try {
      await confirmPasswordSaved();
      setOutcome("confirmed");
    } catch (error) {
      setFailure(failureText(error));
    }
    setMade(null);
    void client.invalidateQueries({ queryKey: accountKeys.me });
  }

  const supabase = me.data?.sign_in === "supabase";
  const pending = supabase ? null : me.data?.pending_expires_at;
  return (
    <div className="flex max-w-xl flex-col gap-3">
      <Heading>Your password</Heading>
      {me.data ? (
        <p className="text-sm text-muted-foreground">
          You are user {me.data.user_number} ({me.data.role}).
        </p>
      ) : null}
      {pending && outcome !== "dropped" ? (
        <p className="text-sm" data-testid="pending-note">
          A new password is waiting. Sign in with it once before {formatWhen(pending)} to make it your password. Until
          then, your current password still works.
        </p>
      ) : null}
      <form className="flex flex-col gap-3" onSubmit={(e) => void submit(e)}>
        <label className="flex flex-col gap-1 text-sm">
          Current password
          <Input
            type="password"
            autoComplete="current-password"
            value={current}
            onChange={(e) => setCurrent(e.target.value)}
            required
          />
        </label>
        <KindChoice kind={kind} onChange={setKind} name="my-kind" />
        <div>
          <Button type="submit" disabled={busy || current.length === 0}>
            Make a new password
          </Button>
        </div>
      </form>
      <Failure text={failure} />
      {outcome === "confirmed" ? (
        <div className="flex flex-col gap-2 text-sm" role="status">
          <p>
            Sign in with your new password once to make it your password. Your other sessions then end. If you do not
            use it within 24 hours, it is dropped and your current password stays.
          </p>
          <div>
            <Button variant="outline" size="sm" onClick={() => void signOut("Sign in with your new password.")}>
              Sign out now
            </Button>
          </div>
        </div>
      ) : null}
      {outcome === "dropped" ? (
        <p className="text-sm" role="status">
          {supabase
            ? "You closed it before you clicked Done, so nothing changed. Your old password still works."
            : "You closed it before you saved it, so it will not work. Make a new one when you are ready."}
        </p>
      ) : null}
      {made ? (
        <ShowOnceDialog
          title="Your new password"
          description={
            made.supabase
              ? "Save it in your password manager now. Your new password starts when you tick “I saved it in a safe place” and click Done. If you close this first, nothing changes."
              : "Save it in your password manager now. It is not your password until you sign in with it once."
          }
          label="New password"
          secret={made.password}
          onClose={close}
        >
          <label className="flex items-center gap-2 text-sm">
            <input type="checkbox" checked={saved} onChange={(e) => setSaved(e.target.checked)} />I saved it in a safe
            place
          </label>
          <div className="flex justify-end">
            <Button disabled={!saved || saving} onClick={() => void done()}>
              Done
            </Button>
          </div>
        </ShowOnceDialog>
      ) : null}
    </div>
  );
}

// ---- 2. My team (owner) ------------------------------------------------------------------------------

/** Supabase may not give an email (no admin key, or no answer): the user number names them then. */
const nameOf = (member: TeamMember) => member.email ?? `User ${member.user_number}`;

function TeamPasswords() {
  const team = useQuery({ queryKey: accountKeys.team, queryFn: getTeam });
  const [target, setTarget] = useState<TeamMember | null>(null);
  const [kind, setKind] = useState<PasswordKind>("words");
  const [failure, setFailure] = useState<string | null>(null);
  const [made, setMade] = useState<{ who: string; password: string } | null>(null);
  const canAdd = team.data?.can_add !== false;

  const [adding, setAdding] = useState(false);
  const [switching, setSwitching] = useState<TeamMember | null>(null);

  async function add(email: string, role: NewMemberRole, ownerPassword: string) {
    setFailure(null);
    try {
      const answer = await addMember(email, role, ownerPassword, kind);
      setMade({ who: email, password: answer.password });
    } catch (error) {
      setFailure(failureText(error));
    }
    void team.refetch();
  }

  async function switchMember(member: TeamMember, ownerPassword: string) {
    setFailure(null);
    try {
      await setMemberActive(member.user_id, !member.active, ownerPassword);
    } catch (error) {
      setFailure(failureText(error));
    }
    void team.refetch();
  }

  async function reset(member: TeamMember, ownerPassword: string) {
    setFailure(null);
    try {
      const answer = await resetMemberPassword(member.user_id, ownerPassword, kind);
      setMade({ who: nameOf(member), password: answer.password });
    } catch (error) {
      setFailure(failureText(error));
    }
  }

  return (
    <div className="flex max-w-xl flex-col gap-3">
      <Heading>My team</Heading>
      <p className="text-sm text-muted-foreground">
        {canAdd ? (
          "A reset works at once: the old password stops and that person is signed out. Give them the new one yourself. They must change it when they sign in."
        ) : (
          <>
            To add members or reset passwords here, the server needs a Supabase secret key.{" "}
            <a className="underline" href={SUPABASE_GUIDE_URL} target="_blank" rel="noopener noreferrer">
              How to do both without it
            </a>
          </>
        )}
      </p>
      <div>
        <Button size="sm" disabled={!canAdd} onClick={() => setAdding(true)}>
          Add a member
        </Button>
      </div>
      {canAdd ? <KindChoice kind={kind} onChange={setKind} name="team-kind" /> : null}
      {team.isError ? <Failure text={failureText(team.error)} /> : null}
      <table className="w-full text-left text-sm">
        <thead className="text-muted-foreground max-sm:sr-only">
          <tr>
            <th className="py-2 pr-3 font-medium">User</th>
            <th className="py-2 pr-3 font-medium">Email</th>
            <th className="py-2 pr-3 font-medium">Role</th>
            <th className="py-2 font-medium">
              <span className="sr-only">Action</span>
            </th>
          </tr>
        </thead>
        <tbody>
          {(team.data?.members ?? []).map((m) => (
            // On a phone a row wraps: number, email and role, then the buttons.
            <tr key={m.user_id} className="border-t border-border max-sm:flex max-sm:flex-wrap">
              <td className="py-2 pr-3">{m.user_number}</td>
              <td className="min-w-0 py-2 pr-3 [overflow-wrap:anywhere]">{nameOf(m)}</td>
              <td className="py-2 pr-3">
                {m.role}
                {m.active ? null : " (switched off)"}
              </td>
              <td className="py-2 max-sm:w-full">
                <div className="flex flex-wrap justify-end gap-2 max-sm:justify-start sm:flex-nowrap">
                  {m.can_reset ? (
                    <Button variant="outline" size="sm" onClick={() => setTarget(m)}>
                      Reset password
                    </Button>
                  ) : null}
                  {m.can_switch ? (
                    <Button variant="outline" size="sm" onClick={() => setSwitching(m)}>
                      {m.active ? "Switch off" : "Switch on"}
                    </Button>
                  ) : null}
                </div>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      <Failure text={failure} />
      {adding ? (
        <AddMemberDialog
          onCancel={() => setAdding(false)}
          onAdd={(email, role, ownerPassword) => {
            void add(email, role, ownerPassword);
            setAdding(false);
          }}
        />
      ) : null}
      {switching ? (
        <PasswordCheckDialog
          title={`Switch ${switching.active ? "off" : "on"} ${nameOf(switching)}?`}
          description={
            switching.active
              ? "They are signed out now and cannot sign in until you switch them on. Type your own password to go on."
              : "They can sign in again with their password. Type your own password to go on."
          }
          confirmLabel={switching.active ? "Switch off" : "Switch on"}
          destructive={switching.active}
          onCancel={() => setSwitching(null)}
          onConfirm={(ownerPassword) => {
            void switchMember(switching, ownerPassword);
            setSwitching(null);
          }}
        />
      ) : null}
      {target ? (
        <PasswordCheckDialog
          title={`Reset the password of ${nameOf(target)}?`}
          description="Their current password stops working now and they are signed out. You see the new one once. Type your own password to go on."
          confirmLabel="Reset password"
          destructive
          onCancel={() => setTarget(null)}
          onConfirm={(ownerPassword) => {
            void reset(target, ownerPassword);
            setTarget(null);
          }}
        />
      ) : null}
      {made ? (
        <ShowOnceDialog
          title={`New password for ${made.who}`}
          description="Give it to them in person or by phone. It works now, and they must change it when they sign in."
          label="New password"
          secret={made.password}
          onClose={() => setMade(null)}
        />
      ) : null}
    </div>
  );
}

// ---- 3. Encryption key (owner) ---------------------------------------------------------------------

function EncryptionKey() {
  const client = useQueryClient();
  const status = useQuery({ queryKey: accountKeys.key, queryFn: getKeyStatus });
  const [confirming, setConfirming] = useState(false);
  const [asking, setAsking] = useState(false);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const [words, setWords] = useState<string | null>(null);
  const [written, setWritten] = useState(false);

  async function rotate() {
    setBusy(true);
    setFailure(null);
    try {
      await rotateKey();
      await signOut(ROTATED_NOTICE); // every web session ended with the old sign-in key
    } catch (error) {
      setFailure(failureText(error));
    } finally {
      setBusy(false);
    }
  }

  async function backup(ownerPassword: string) {
    setBusy(true);
    setFailure(null);
    try {
      const answer = await exportKeyBackup(ownerPassword);
      saveFile(answer.filename, answer.file_text);
      setWritten(false);
      setWords(answer.passphrase);
      void client.invalidateQueries({ queryKey: accountKeys.key });
    } catch (error) {
      setFailure(failureText(error));
    } finally {
      setBusy(false);
    }
  }

  async function wroteDown() {
    setWords(null); // the words leave the page whatever the answer
    try {
      await confirmKeyBackupSaved(); // only this clears the fresh-backup banner (Q183)
      clearNewKeyBackup();
    } catch (error) {
      setFailure(failureText(error));
    }
    void client.invalidateQueries({ queryKey: accountKeys.key });
  }

  const s = status.data;
  const fromEnv = s?.source === "environment";
  const hosted = s?.hosted === true;
  const countdown = countdownText(s);
  const banner = keyBanner(s);
  const askBackup = backupBanner(s);
  return (
    <div className="flex max-w-xl flex-col gap-3">
      <Heading>Encryption key</Heading>
      {banner ? <BannerLine banner={banner} /> : null}
      {askBackup ? <BannerLine banner={askBackup} /> : null}
      {status.isError ? <Failure text={failureText(status.error)} /> : null}
      {countdown ? (
        <p className="text-sm font-medium" data-testid="key-countdown">
          {countdown}
        </p>
      ) : null}
      {s ? (
        <dl className="grid grid-cols-[max-content_1fr] gap-x-4 gap-y-1 text-sm">
          <dt className="text-muted-foreground">Kept in</dt>
          <dd>{hosted ? "the server's secret store" : fromEnv ? ".env (set by hand)" : "the key file FinHive made"}</dd>
          <dt className="text-muted-foreground">Version</dt>
          <dd>{s.version}</dd>
          <dt className="text-muted-foreground">Last rotated</dt>
          <dd>{s.rotated_on ? formatDate(s.rotated_on) : "Not yet"}</dd>
          <dt className="text-muted-foreground">Next rotation</dt>
          <dd>{s.due_on ? formatDate(s.due_on) : "Not automatic"}</dd>
          <dt className="text-muted-foreground">Last key backup</dt>
          <dd>
            {s.backup_exported_on ? formatDate(s.backup_exported_on) : "Never"}
            {s.backup_outdated ? ". This backup is for the old key: it does not open the ledger as it is now." : null}
          </dd>
        </dl>
      ) : null}
      <p className="text-sm text-muted-foreground">
        {hosted
          ? "The hosted key is rotated once a year, by you, with the rotation job. FinHive does not rotate it."
          : "FinHive rotates the key every 90 days when it starts, after a backup. Download a new key backup after each rotation, and keep it away from this computer."}
      </p>
      <div className="flex flex-wrap gap-2">
        <Button variant="outline" disabled={busy || !s || fromEnv} onClick={() => setConfirming(true)}>
          Rotate now
        </Button>
        <Button variant="outline" disabled={busy || !s || fromEnv} onClick={() => setAsking(true)}>
          Download key backup
        </Button>
      </div>
      <Failure text={failure} />
      {hosted ? <ReminderAddresses /> : null}
      <ConfirmDialog
        open={confirming}
        onOpenChange={setConfirming}
        title="Rotate the encryption key now?"
        description={
          "FinHive backs up the ledger, then moves every encrypted value to a new key. Every FinHive Web " +
          "session ends, yours too, so you sign in again. Download a new key backup after it."
        }
        confirmLabel="Rotate now"
        onConfirm={() => {
          setConfirming(false);
          void rotate();
        }}
      />
      {asking ? (
        <PasswordCheckDialog
          title="Download a key backup"
          description="The backup file and its 6 words together open your ledger. Type your own password to go on."
          confirmLabel="Download"
          onCancel={() => setAsking(false)}
          onConfirm={(ownerPassword) => {
            setAsking(false);
            void backup(ownerPassword);
          }}
        />
      ) : null}
      {words ? (
        <ShowOnceDialog
          title="Key backup passphrase"
          description="Your browser saved the key backup file. These 6 words open it. Keep them apart from the file."
          label="Passphrase"
          secret={words}
          onClose={() => setWords(null)}
        >
          <label className="flex items-center gap-2 text-sm">
            <input type="checkbox" checked={written} onChange={(e) => setWritten(e.target.checked)} />I wrote down the 6
            words
          </label>
          <div className="flex justify-end">
            <Button disabled={!written} onClick={() => void wroteDown()}>
              Done
            </Button>
          </div>
        </ShowOnceDialog>
      ) : null}
    </div>
  );
}
