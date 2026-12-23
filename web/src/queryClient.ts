import { QueryClient } from "@tanstack/react-query";
import { onSignedOut } from "@/auth/session";

// In memory only: no persister, so no security data is written to the browser's storage (Q36).
export const queryClient = new QueryClient({
  defaultOptions: { queries: { retry: 1, refetchOnWindowFocus: false } },
});

// Signing out (or losing the session, here or in another tab) empties what the page holds, so the
// next person sees none of it.
onSignedOut(() => queryClient.clear());
