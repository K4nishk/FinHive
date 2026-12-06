import { useEffect, type ReactNode } from "react";
import { SignIn } from "./SignIn";
import { startSession, useSession } from "./session";

/**
 * What the page shows before the app: on the real API a silent sign-in through the cookie (a page
 * reload), then the sign-in screen until there is a session. The stand-in server needs no sign-in.
 */
export function Gate({ mock, children }: { mock: boolean; children: ReactNode }) {
  const session = useSession();
  useEffect(() => {
    if (!mock) void startSession();
  }, [mock]);
  if (mock || session.status === "signedIn") return <>{children}</>;
  if (session.status === "loading") return <p className="p-6 text-sm text-muted-foreground">Loading...</p>;
  return <SignIn notice={session.notice} />;
}
