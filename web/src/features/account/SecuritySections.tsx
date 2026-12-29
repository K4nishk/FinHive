// Account settings, owner: the AI service's key (Q247), the security record (Q246) and Lock down
// (Q245). A pasted key is in this page's state only until it is sent.
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { lockDown } from "@/api/key";
import {
  getActivity,
  getAskKeyStatus,
  removeAskKey,
  saveAskKey,
  type ActivityItem,
  type AskKeyStatus,
} from "@/api/security";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { keyStateKey, useKeyState } from "@/features/key/useKeyState";
import { formatWhen } from "@/lib/utils";
import { failureText } from "./accountText";

export const activityKey = ["security", "activity"] as const;
const askKeyKey = ["security", "ask-key"] as const;

const ACTIONS: Record<ActivityItem["action"], string> = {
  signed_in: "Signed in",
  sign_in_failed: "Wrong password at sign-in",
  sign_in_blocked: "Sign-in blocked: too many wrong passwords",
  securities_exported: "Exported the securities",
  deposits_exported: "Exported the deposits",
  pan_shown: "Showed a full PAN",
  password_changed: "Changed their password",
  team_changed: "Changed the team",
  key_backup: "Downloaded a key backup",
  key_moved: "Moved the encryption key",
  key_replaced: "Made a new encryption key",
  ask_key_changed: "Changed Ask FinHive's key",
  locked_down: "Locked FinHive down",
};

function who(item: ActivityItem): string {
  if (item.by_you) return "you";
  return item.user_number === null ? "unknown email" : `user ${item.user_number}`;
}

const keptText = (status: AskKeyStatus): string => {
  if (status.kept_in === "finhive") return "A key is saved in FinHive, encrypted.";
  if (status.kept_in === "env_file") return "The key is in the .env file, in plain text. Paste it here instead.";
  return "No key is set, so Ask FinHive cannot answer.";
};

export function AskKeySection() {
  const client = useQueryClient();
  const status = useQuery({ queryKey: askKeyKey, queryFn: getAskKeyStatus, retry: false });
  const [typed, setTyped] = useState("");
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  if (!status.data) return null; // a hosted FinHive keeps this key itself

  async function run(step: () => Promise<void>) {
    setBusy(true);
    setFailure(null);
    try {
      await step();
    } catch (error) {
      setFailure(failureText(error));
    } finally {
      setBusy(false);
      void client.invalidateQueries({ queryKey: ["security"] });
    }
  }
  const save = (event: FormEvent) => {
    event.preventDefault();
    const key = typed.trim();
    setTyped(""); // never kept after the request
    void run(() => saveAskKey(key));
  };

  return (
    <div className="flex max-w-xl flex-col gap-3">
      <h2 className="text-base font-semibold">Ask FinHive's key</h2>
      <p className="text-sm" data-testid="ask-key-status">
        {keptText(status.data)}
      </p>
      {status.data.kept_in === "finhive" && status.data.in_env_file ? (
        <p className="text-sm text-destructive">
          A key is also in the .env file, in plain text. Open that file and delete the line OPENROUTER_API_KEY.
        </p>
      ) : null}
      <form className="flex flex-col gap-3" onSubmit={save}>
        <label className="flex flex-col gap-1 text-sm">
          OpenRouter key
          <Input
            type="password"
            autoComplete="off"
            spellCheck={false}
            value={typed}
            onChange={(e) => setTyped(e.target.value)}
          />
        </label>
        <p className="text-sm text-muted-foreground">
          Each question costs a little money. Set a low credit limit on the key at OpenRouter. FinHive never shows the
          key again.
        </p>
        {failure ? (
          <p role="alert" className="text-sm text-destructive">
            {failure}
          </p>
        ) : null}
        <div className="flex gap-2">
          <Button type="submit" disabled={busy || typed.trim().length < 16}>
            Save the key
          </Button>
          {status.data.kept_in === "finhive" ? (
            <Button type="button" variant="outline" disabled={busy} onClick={() => void run(removeAskKey)}>
              Remove the key
            </Button>
          ) : null}
        </div>
      </form>
    </div>
  );
}

export function SecurityRecord() {
  const [all, setAll] = useState(false);
  const activity = useQuery({ queryKey: activityKey, queryFn: getActivity, retry: false });
  const items = activity.data?.items ?? [];
  return (
    <div className="flex max-w-xl flex-col gap-3">
      <h2 className="text-base font-semibold">Security record</h2>
      <p className="text-sm text-muted-foreground">
        Sign-ins, exports, full PANs shown and key changes. Somebody who controls this PC could change it.
      </p>
      {activity.isError ? <p className="text-sm text-destructive">{failureText(activity.error)}</p> : null}
      <ul className="grid gap-1 text-sm" aria-label="Security record">
        {(all ? items : items.slice(0, 10)).map((item, index) => (
          <li key={`${item.at}-${index}`}>
            {formatWhen(item.at)}: {ACTIONS[item.action]} ({who(item)})
          </li>
        ))}
      </ul>
      {!all && items.length > 10 ? (
        <div>
          <Button variant="outline" size="sm" onClick={() => setAll(true)}>
            Show all {items.length}
          </Button>
        </div>
      ) : null}
    </div>
  );
}

export function LockDownSection() {
  const client = useQueryClient();
  const state = useKeyState(true).data;
  const [asking, setAsking] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  if (state?.can_lock !== true) return null;

  async function go() {
    setAsking(false);
    try {
      await lockDown();
    } catch (error) {
      setFailure(failureText(error));
    }
    await client.invalidateQueries({ queryKey: keyStateKey });
  }

  return (
    <div className="flex max-w-xl flex-col gap-3">
      <h2 className="text-base font-semibold">Lock down</h2>
      <p className="text-sm text-muted-foreground">
        Use this if you think that somebody else is in FinHive or in this PC. It signs everybody out, forgets the key
        and shows the next steps.
      </p>
      {failure ? (
        <p role="alert" className="text-sm text-destructive">
          {failure}
        </p>
      ) : null}
      <div>
        <Button variant="destructive" onClick={() => setAsking(true)}>
          Lock down
        </Button>
      </div>
      <ConfirmDialog
        open={asking}
        onOpenChange={setAsking}
        title="Lock FinHive down?"
        description="Everybody is signed out now, and work that is not saved is lost. Your data stays as it is."
        confirmLabel="Lock down now"
        onConfirm={() => void go()}
      />
    </div>
  );
}
