// Once the key has left FinHive's own folder: an offer to replace it (Q228). Nothing is forced, and
// Account settings still has "Rotate now". After a new key, the next sign-in in this tab asks for a new backup.
import { useState } from "react";
import { rotateKey } from "@/api/accountSettings";
import { ApiError } from "@/api/client";
import { signOut } from "@/auth/session";
import { Button } from "@/components/ui/button";
import { failureText, ROTATED_NOTICE } from "@/features/account/accountText";
import { TEXT } from "./keyText";
import { oweNewKeyBackup } from "./newKeyFlag";

export function NewKeyOffer({ onClose }: { onClose: () => void }) {
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const [inPlace, setInPlace] = useState(false);

  async function make() {
    setBusy(true);
    setFailure(null);
    try {
      await rotateKey();
      oweNewKeyBackup();
      await signOut(ROTATED_NOTICE); // every web session ended with the old sign-in key
    } catch (error) {
      // The new key is there already and only a restart is missing: a second try would make another.
      if (error instanceof ApiError && error.code === "reencrypt_pending") {
        oweNewKeyBackup();
        setInPlace(true);
      }
      setFailure(failureText(error));
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <p className="text-sm">{TEXT.newKeyLead}</p>
      <p className="text-sm text-muted-foreground">{TEXT.newKeyAfter}</p>
      {failure ? (
        <p role="alert" className="text-sm text-destructive">
          {failure}
        </p>
      ) : null}
      <div className="flex justify-end gap-2">
        <Button variant="outline" disabled={busy} onClick={onClose}>
          {inPlace ? TEXT.goOn : TEXT.notNow}
        </Button>
        {inPlace ? null : (
          <Button disabled={busy} onClick={() => void make()}>
            {busy ? TEXT.makingNewKey : TEXT.makeNewKey}
          </Button>
        )}
      </div>
    </>
  );
}
