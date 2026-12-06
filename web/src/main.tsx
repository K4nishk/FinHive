import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { Toaster } from "sonner";
import { App } from "./App";
import { API_MOCK } from "./api/mode";
import { RoleProvider } from "./auth/role";
import { Gate } from "./auth/Gate";
import { onSignedOut } from "./auth/session";
import "./index.css";

// In memory only: no persister, so no loan data is written to the browser's storage (Q36).
const queryClient = new QueryClient({
  defaultOptions: { queries: { retry: 1, refetchOnWindowFocus: false } },
});

// Signing out (or losing the session) empties what the page holds, so the next person sees none of it.
onSignedOut(() => queryClient.clear());

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <RoleProvider>
        <Gate mock={API_MOCK}>
          <App />
        </Gate>
        <Toaster position="bottom-right" richColors closeButton />
      </RoleProvider>
    </QueryClientProvider>
  </StrictMode>,
);
