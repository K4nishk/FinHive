// FinHive is locked: its key is not at the saved place (Q213). Look again, or restore from the key
// backup to a new place when the drive is lost. No sign-in: no data is open.
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState, type ChangeEvent, type FormEvent, type ReactNode } from "react";
import { getRestorePlaces, lookAgain, restoreKey, type KeyState } from "@/api/key";
import { sessionLost } from "@/auth/session";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { keyFailure, lockedLead, TEXT, wordsOf } from "./keyText";
import { PlaceChooser } from "./PlaceChooser";
import { keyStateKey } from "./useKeyState";

export function KeyCard({ title, children }: { title: string; children: ReactNode }) {
  return (
    <main className="flex h-full items-start justify-center overflow-y-auto p-4">
      <section className="grid w-full max-w-lg gap-3">
        <h1 className="text-lg font-semibold">{title}</h1>
        {children}
      </section>
    </main>
  );
}

function readText(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result));
    reader.onerror = () => reject(reader.error);
    reader.readAsText(file);
  });
}

export function LockedScreen({ state }: { state: KeyState }) {
  const client = useQueryClient();
  const [restoring, setRestoring] = useState(false);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);

  async function retry() {
    setBusy(true);
    setFailure(null);
    try {
      const answer = await lookAgain();
      if (answer.state !== "locked" && state.needs_sign_in) sessionLost(TEXT.lockedSignIn);
      client.setQueryData(keyStateKey, answer);
      if (answer.state === "locked") setFailure(TEXT.stillMissing);
    } catch {
      // Another tab may have opened it, so that this route is gone: ask where things stand.
      await client.invalidateQueries({ queryKey: keyStateKey });
    } finally {
      setBusy(false);
    }
  }

  // Q243: the drive was taken out and is back, so nothing more is asked. Once for each return.
  const back = state.locked_by !== null && state.key_there === true && !state.needs_sign_in;
  const tried = useRef(false);
  useEffect(() => {
    if (!back) tried.current = false;
    else if (!tried.current) {
      tried.current = true;
      void retry();
    }
  });

  if (restoring) return <Restore onBack={() => setRestoring(false)} />;
  if (state.locked_by) {
    return (
      <KeyCard title={TEXT.finhiveLocked}>
        <p className="text-sm">
          {TEXT.lockedBy[state.locked_by]} {TEXT.keyForgotten}
        </p>
        {state.locked_by === "lockdown" ? (
          <ol className="grid list-decimal gap-1 pl-5 text-sm">
            {TEXT.lockdownSteps.map((step) => (
              <li key={step}>{step}</li>
            ))}
          </ol>
        ) : null}
        {state.reason && state.reason !== "missing" ? <p className="text-sm">{lockedLead(state)}</p> : null}
        <p className="text-sm font-medium">
          {!state.needs_sign_in ? TEXT.opensByItself : state.replug_opens ? TEXT.replug : TEXT.signInToOpen}
        </p>
        {failure ? (
          <p role="alert" className="text-sm text-destructive">
            {failure}
          </p>
        ) : null}
        <div className="flex flex-wrap gap-2">
          <Button variant="outline" disabled={busy} onClick={() => void retry()}>
            {state.needs_sign_in ? TEXT.openWithPassword : TEXT.lookAgain}
          </Button>
          <Button variant="outline" onClick={() => setRestoring(true)}>
            {TEXT.driveLost}
          </Button>
        </div>
      </KeyCard>
    );
  }
  return (
    <KeyCard title={TEXT.lockedTitle}>
      <p className="break-words text-sm">{lockedLead(state)}</p>
      {failure ? (
        <p role="alert" className="text-sm text-destructive">
          {failure}
        </p>
      ) : null}
      <div className="flex flex-wrap gap-2">
        <Button disabled={busy} onClick={() => void retry()}>
          {TEXT.lookAgain}
        </Button>
        <Button variant="outline" onClick={() => setRestoring(true)}>
          {TEXT.driveLost}
        </Button>
      </div>
    </KeyCard>
  );
}

function Restore({ onBack }: { onBack: () => void }) {
  const client = useQueryClient();
  const places = useQuery({ queryKey: ["key", "restore-places"], queryFn: getRestorePlaces, gcTime: 0 });
  const [backup, setBackup] = useState("");
  const [words, setWords] = useState("");
  const [folder, setFolder] = useState("");
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);

  async function choose(event: ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    // A key backup is about 1 KB: anything large is not one, and is not read.
    setBackup(file && file.size <= 12_000 ? await readText(file) : file ? "{}" : "");
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setFailure(null);
    try {
      const answer = await restoreKey({ backup, words: wordsOf(words).join(" "), folder });
      setWords("");
      client.setQueryData(keyStateKey, answer);
    } catch (error) {
      setFailure(keyFailure(error));
    } finally {
      setBusy(false);
    }
  }

  return (
    <KeyCard title={TEXT.restoreTitle}>
      <p className="text-sm text-muted-foreground">{TEXT.restoreLead}</p>
      <form className="flex flex-col gap-3" onSubmit={(e) => void submit(e)}>
        <label className="flex flex-col gap-1 text-sm">
          {TEXT.backupFile}
          <input type="file" accept=".json,application/json" onChange={(e) => void choose(e)} />
        </label>
        <label className="flex flex-col gap-1 text-sm">
          {TEXT.sixWords}
          <Input value={words} autoComplete="off" spellCheck={false} onChange={(e) => setWords(e.target.value)} />
        </label>
        <h2 className="text-base font-semibold">{TEXT.newPlace}</h2>
        <PlaceChooser legend={TEXT.newPlace} places={places.data ?? []} value={folder} onChange={setFolder} />
        {failure ? (
          <p role="alert" className="text-sm text-destructive">
            {failure}
          </p>
        ) : null}
        <div className="flex justify-between gap-2">
          <Button type="button" variant="outline" onClick={onBack}>
            Back
          </Button>
          <Button type="submit" disabled={busy || !backup || wordsOf(words).length !== 6 || folder.trim() === ""}>
            {TEXT.restore}
          </Button>
        </div>
      </form>
    </KeyCard>
  );
}
