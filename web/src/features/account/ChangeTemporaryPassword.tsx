// A temporary password (Q226): the person chooses their own or signs out. The server refuses every other
// route until then; this screen is what the page shows instead of the app.
import { Button } from "@/components/ui/button";
import { signOut } from "@/auth/session";
import { YourPassword } from "./AccountSettings";

export function ChangeTemporaryPassword() {
  return (
    <main className="flex h-full flex-col items-center gap-4 overflow-y-auto p-4">
      <div className="w-full max-w-xl">
        <h1 className="text-lg font-semibold tracking-tight">Choose a new password</h1>
        <p className="text-sm text-muted-foreground">
          Your password is a temporary one. Make your own to use FinHive. Under Current password, type the temporary
          one.
        </p>
      </div>
      <YourPassword />
      <Button variant="ghost" size="sm" onClick={() => void signOut()}>
        Sign out
      </Button>
    </main>
  );
}
