// The two screens that stand before the app (Q213, Q214). `KeyGate` is outside the sign-in: a locked
// FinHive has no data to sign in to. `SetupGate` is inside it: the owner gives the key its place
// before anything else, and nobody else gets past until that is done.
import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useState, type ReactNode } from "react";
import { onKeyLocked } from "@/api/client";
import type { Moved } from "@/api/key";
import { useRole } from "@/auth/role";
import { signOut } from "@/auth/session";
import { Button } from "@/components/ui/button";
import { TEXT } from "./keyText";
import { IdleWatch } from "./IdleWatch";
import { KeyCard, LockedScreen } from "./LockedScreen";
import { MoveKeyFlow } from "./MoveKeyFlow";
import { NewKeyBackup } from "./NewKeyBackup";
import { newKeyBackupOwed } from "./newKeyFlag";
import { NewKeyOffer } from "./NewKeyOffer";
import { keyStateKey, useKeyState } from "./useKeyState";

const loading = <p className="p-6 text-sm text-muted-foreground">Loading...</p>;

export function KeyGate({ mock, children }: { mock: boolean; children: ReactNode }) {
  const state = useKeyState(!mock);
  const client = useQueryClient();
  const locked = state.data?.state === "locked";
  useEffect(() => onKeyLocked(() => void client.invalidateQueries({ queryKey: keyStateKey })), [client]);
  useEffect(() => {
    // The page forgets what it holds, as the server does.
    if (locked) client.removeQueries({ predicate: ({ queryKey }) => queryKey[0] !== "key" });
  }, [locked, client]);
  if (mock) return <>{children}</>;
  if (state.isPending) return loading;
  if (state.data?.state === "locked") return <LockedScreen state={state.data} />;
  return <>{children}</>;
}

export function SetupGate({ mock, children }: { mock: boolean; children: ReactNode }) {
  const client = useQueryClient();
  const state = useKeyState(!mock);
  const { role } = useRole();
  const [settingUp, setSettingUp] = useState(false);
  const [moved, setMoved] = useState<Moved | null>(null);
  const [offerClosed, setOfferClosed] = useState(false);
  // Read once, when the sign-in mounts this: a key made later in this session asks at the next one.
  const [backupOwed, setBackupOwed] = useState(newKeyBackupOwed);
  const needed = state.data?.state === "setup";

  // Once the owner has started, the "ready" screen stays until it is closed, whatever a refetch says.
  useEffect(() => {
    if (needed) setSettingUp(true);
  }, [needed]);

  if (mock) return <>{children}</>;
  if (state.isPending) return loading;
  if (!needed && !settingUp) {
    if (backupOwed && role === "owner") return <NewKeyBackup onSaved={() => setBackupOwed(false)} />;
    return (
      <>
        <IdleWatch enabled />
        {children}
      </>
    );
  }
  if (role !== "owner") {
    return (
      <KeyCard title={TEXT.waitingTitle}>
        <p className="text-sm">{TEXT.waitingLead}</p>
        <div>
          <Button variant="outline" onClick={() => void signOut()}>
            Sign out
          </Button>
        </div>
      </KeyCard>
    );
  }
  if (moved?.offer_rotation && !offerClosed) {
    return (
      <KeyCard title={TEXT.newKeyTitle}>
        <p className="text-sm">{TEXT.moved}</p>
        {moved.old_copy_left ? <p className="text-sm text-destructive">{TEXT.oldCopyLeft}</p> : null}
        <NewKeyOffer onClose={() => setOfferClosed(true)} />
      </KeyCard>
    );
  }
  if (moved) {
    return (
      <KeyCard title={TEXT.readyTitle}>
        <p className="text-sm">{TEXT.moved}</p>
        <p className="text-sm">{TEXT.readyLead}</p>
        {moved.old_copy_left ? <p className="text-sm text-destructive">{TEXT.oldCopyLeft}</p> : null}
        <div className="flex justify-end">
          <Button
            onClick={() => {
              setSettingUp(false);
              setMoved(null);
            }}
          >
            {TEXT.open}
          </Button>
        </div>
      </KeyCard>
    );
  }
  return (
    <KeyCard title={TEXT.chooseTitle}>
      <p className="text-sm text-muted-foreground">{TEXT.chooseLead}</p>
      <MoveKeyFlow
        onMoved={(answer) => {
          // The server is open from here on. A new key signs the owner out, and this step must not
          // be asked again after the sign-in.
          client.setQueryData(keyStateKey, { state: "open" });
          void client.invalidateQueries({ queryKey: keyStateKey });
          setMoved(answer);
        }}
      />
    </KeyCard>
  );
}
