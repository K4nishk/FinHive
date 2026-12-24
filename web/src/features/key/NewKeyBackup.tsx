// The first screen of the owner's next sign-in after the offer made a new key (Q214, Q228): save its
// backup file and 6 words before the app opens. The same calls and confirm as Account settings.
import { useState, type FormEvent } from "react";
import { confirmKeyBackupSaved, exportKeyBackup } from "@/api/accountSettings";
import { signOut } from "@/auth/session";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { failureText } from "@/features/account/accountText";
import { ShowOnceDialog } from "@/features/account/ShowOnceDialog";
import { TEXT } from "./keyText";
import { KeyCard } from "./LockedScreen";
import { clearNewKeyBackup } from "./newKeyFlag";
import { saveFile } from "./saveFile";

export function NewKeyBackup({ onSaved }: { onSaved: () => void }) {
  const [password, setPassword] = useState("");
  const [words, setWords] = useState<string | null>(null);
  const [written, setWritten] = useState(false);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);

  async function run(step: () => Promise<void>) {
    setBusy(true);
    setFailure(null);
    try {
      await step();
    } catch (error) {
      setFailure(failureText(error));
    } finally {
      setBusy(false);
    }
  }

  const download = (event: FormEvent) => {
    event.preventDefault();
    const typed = password;
    setPassword(""); // never kept after the request
    void run(async () => {
      const answer = await exportKeyBackup(typed);
      saveFile(answer.filename, answer.file_text);
      setWritten(false);
      setWords(answer.passphrase);
    });
  };

  const done = () => {
    setWords(null); // the words leave the page whatever the answer
    void run(async () => {
      await confirmKeyBackupSaved();
      clearNewKeyBackup();
      onSaved();
    });
  };

  return (
    <KeyCard title={TEXT.newBackupTitle}>
      <p className="text-sm">{TEXT.newBackupLead}</p>
      <form className="flex flex-col gap-3" onSubmit={download}>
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
        {failure ? (
          <p role="alert" className="text-sm text-destructive">
            {failure}
          </p>
        ) : null}
        <div className="flex justify-between gap-2">
          <Button type="button" variant="outline" onClick={() => void signOut()}>
            Sign out
          </Button>
          <Button type="submit" disabled={busy || password === ""}>
            {TEXT.saveBackup}
          </Button>
        </div>
      </form>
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
            <Button disabled={!written} onClick={done}>
              Done
            </Button>
          </div>
        </ShowOnceDialog>
      ) : null}
    </KeyCard>
  );
}
