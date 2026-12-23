import { useEffect, type ReactNode } from "react";
import { SignedOut } from "./SignedOut";
import { ChangeTemporaryPassword } from "@/features/account/ChangeTemporaryPassword";
import { Button } from "@/components/ui/button";
import { retrySession, startSession, useSession } from "./session";

/**
 * What the page shows before the app: on the real API a silent sign-in through the cookie (a page
 * reload), then the sign-in screen until there is a session (on the first start: the owner's set-up).
 * The stand-in server needs no sign-in.
 */
export function Gate({ mock, children }: { mock: boolean; children: ReactNode }) {
  const session = useSession();
  useEffect(() => {
    if (!mock) void startSession();
  }, [mock]);
  if (!mock && session.status === "signedIn" && session.mustChangePassword) return <ChangeTemporaryPassword />;
  if (mock || session.status === "signedIn") return <>{children}</>;
  if (session.status === "loading") return <p className="p-6 text-sm text-muted-foreground">Loading...</p>;
  if (session.status === "unavailable") {
    return (
      <main className="flex h-full items-center justify-center p-4">
        <div className="grid max-w-sm gap-3">
          <p role="alert" className="text-sm">
            {session.notice}
          </p>
          <Button onClick={() => void retrySession()}>Try again</Button>
        </div>
      </main>
    );
  }
  return <SignedOut notice={session.notice} />;
}
