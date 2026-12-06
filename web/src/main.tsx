import { QueryClientProvider } from "@tanstack/react-query";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { Toaster } from "sonner";
import { App } from "./App";
import { API_MOCK } from "./api/mode";
import { RoleProvider } from "./auth/role";
import { Gate } from "./auth/Gate";
import { queryClient } from "./queryClient";
import "./index.css";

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
