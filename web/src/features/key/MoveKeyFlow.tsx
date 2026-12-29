// Give the key a place (Q214): choose it, save a backup and type two of its words back, then move.
// The same three steps at first setup and under Account settings. The owner's password and the six
// words live in this component's state only, and go when it closes.
import { useQuery } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { exportKeyBackup } from "@/api/accountSettings";
import { ApiError } from "@/api/client";
import { checkPlace, getKeyPlaces, moveKey, type Moved } from "@/api/key";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { keyFailure, TEXT, wordsOf } from "./keyText";
import { PlaceChooser } from "./PlaceChooser";
import { saveFile } from "./saveFile";

export function MoveKeyFlow({ onMoved }: { onMoved: (moved: Moved) => void }) {
  const places = useQuery({ queryKey: ["key", "places"], queryFn: getKeyPlaces, gcTime: 0 });
  const [folder, setFolder] = useState("");
  const [checked, setChecked] = useState<{ folder: string; keeps: boolean } | null>(null);
  const [password, setPassword] = useState("");
  const [words, setWords] = useState<string[] | null>(null);
  const [typed, setTyped] = useState("");
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);

  async function run(step: () => Promise<void>) {
    setBusy(true);
    setFailure(null);
    try {
      await step();
    } catch (error) {
      // The backup is gone or stale, or the password was wrong: the words no longer count.
      if (error instanceof ApiError && ["backup_first", "wrong_password"].includes(error.code)) {
        setWords(null);
        setPassword("");
      }
      setFailure(keyFailure(error));
    } finally {
      setBusy(false);
    }
  }

  const choose = (event: FormEvent) => {
    event.preventDefault();
    void run(async () => {
      const answer = await checkPlace(folder);
      if (answer.taken) setFailure(TEXT.taken);
      else setChecked({ folder: answer.folder, keeps: answer.keeps_access_rules });
    });
  };

  const backUp = (event: FormEvent) => {
    event.preventDefault();
    void run(async () => {
      const answer = await exportKeyBackup(password);
      saveFile(answer.filename, answer.file_text);
      setTyped("");
      setWords(wordsOf(answer.passphrase));
    });
  };

  const move = (event: FormEvent) => {
    event.preventDefault();
    void run(async () => {
      const [second, fifth, ...rest] = wordsOf(typed);
      if (!second || !fifth || rest.length > 0) {
        setFailure(TEXT.checkWords);
        return;
      }
      const moved = await moveKey({ current_password: password, folder: checked!.folder, words: [second, fifth] });
      setPassword("");
      setWords(null);
      onMoved(moved);
    });
  };

  const alert = failure ? (
    <p role="alert" className="text-sm text-destructive">
      {failure}
    </p>
  ) : null;

  if (!checked) {
    return (
      <form className="flex flex-col gap-3" onSubmit={choose}>
        <PlaceChooser legend={TEXT.chooseTitle} places={places.data ?? []} value={folder} onChange={setFolder} />
        {places.isError ? <p className="text-sm text-destructive">{keyFailure(places.error)}</p> : null}
        {alert}
        <div className="flex justify-end">
          <Button type="submit" disabled={busy || folder.trim() === ""}>
            Continue
          </Button>
        </div>
      </form>
    );
  }
  return (
    <div className="flex flex-col gap-3">
      <p className="text-sm">
        New place: <span className="break-all font-medium">{checked.folder}</span>
      </p>
      {checked.keeps ? null : <p className="text-sm text-destructive">{TEXT.noAccessRules}</p>}
      <h3 className="text-sm font-semibold">{TEXT.backupTitle}</h3>
      <p className="text-sm text-muted-foreground">{TEXT.backupLead}</p>
      {words ? (
        <>
          <ol className="grid grid-cols-3 gap-2 text-sm" data-testid="backup-words">
            {words.map((word, index) => (
              <li key={index} className="rounded-md border border-border px-2 py-1">
                {index + 1}. {word}
              </li>
            ))}
          </ol>
          <form className="flex flex-col gap-3" onSubmit={move}>
            <label className="flex flex-col gap-1 text-sm">
              {TEXT.checkWords}
              <Input value={typed} autoComplete="off" spellCheck={false} onChange={(e) => setTyped(e.target.value)} />
            </label>
            {alert}
            <div className="flex justify-end">
              <Button type="submit" disabled={busy || typed.trim() === ""}>
                {TEXT.moveNow}
              </Button>
            </div>
          </form>
        </>
      ) : (
        <form className="flex flex-col gap-3" onSubmit={backUp}>
          <label className="flex flex-col gap-1 text-sm">
            {TEXT.ownerPassword}
            <Input
              type="password"
              autoComplete="current-password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              required
            />
          </label>
          {alert}
          <div className="flex justify-between gap-2">
            <Button type="button" variant="outline" onClick={() => setChecked(null)}>
              Back
            </Button>
            <Button type="submit" disabled={busy || password === ""}>
              {TEXT.saveBackup}
            </Button>
          </div>
        </form>
      )}
    </div>
  );
}
