import { UserCog } from "lucide-react";
import { signOut } from "@/auth/session";
import type { Role } from "@/api/types";
import { Button } from "@/components/ui/button";

/** The header's right corner on the real API. Below `sm` only the account icon and Sign out stay. */
export function SessionMenu({ role, onAccount }: { role: Role; onAccount: () => void }) {
  return (
    <div className="ml-auto flex shrink-0 items-center gap-3 text-xs text-muted-foreground">
      <Button variant="ghost" size="sm" onClick={onAccount} aria-label="Account settings">
        <UserCog /> <span className="hidden sm:inline">Account settings</span>
      </Button>
      <span data-testid="signed-in-role" className="hidden sm:inline">
        Signed in as {role}
      </span>
      <Button variant="outline" size="sm" onClick={() => void signOut()}>
        Sign out
      </Button>
    </div>
  );
}
