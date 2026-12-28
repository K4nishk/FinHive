import { useQueryClient } from "@tanstack/react-query";
import { Lock, UserCog } from "lucide-react";
import { toast } from "sonner";
import { lockNow } from "@/api/key";
import { signOut } from "@/auth/session";
import type { Role } from "@/api/types";
import { Button } from "@/components/ui/button";
import { TEXT } from "@/features/key/keyText";
import { keyStateKey, useKeyState } from "@/features/key/useKeyState";
import { failureText } from "./accountText";

/** For everybody signed in, once the key has a place of its own (Q243). */
function LockButton() {
  const client = useQueryClient();
  const state = useKeyState(true).data;
  if (state?.can_lock !== true) return null;
  async function lock() {
    try {
      await lockNow();
    } catch (error) {
      toast.error(failureText(error));
    }
    await client.invalidateQueries({ queryKey: keyStateKey });
  }
  return (
    <Button variant="outline" size="sm" onClick={() => void lock()} aria-label={TEXT.lockNow}>
      <Lock /> <span className="hidden sm:inline">{TEXT.lockNow}</span>
    </Button>
  );
}

/** The header's right corner on the real API. Below `sm` only the account icon, the lock and Sign out stay. */
export function SessionMenu({ role, onAccount }: { role: Role; onAccount: () => void }) {
  return (
    <div className="ml-auto flex shrink-0 items-center gap-3 text-xs text-muted-foreground">
      <Button variant="ghost" size="sm" onClick={onAccount} aria-label="Account settings">
        <UserCog /> <span className="hidden sm:inline">Account settings</span>
      </Button>
      <span data-testid="signed-in-role" className="hidden sm:inline">
        Signed in as {role}
      </span>
      <LockButton />
      <Button variant="outline" size="sm" onClick={() => void signOut()}>
        Sign out
      </Button>
    </div>
  );
}
