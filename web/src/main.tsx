import { QueryClientProvider } from "@tanstack/react-query";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { Toaster } from "sonner";
import { API_MOCK } from "./api/mode";
import { RoleProvider } from "./auth/role";
import { Gate } from "./auth/Gate";
import { KeyGate, SetupGate } from "./features/key/KeyGates";
import { queryClient } from "./queryClient";
import { Root } from "./Root";
import "./index.css";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <RoleProvider>
        <KeyGate mock={API_MOCK}>
          <Gate mock={API_MOCK}>
            <SetupGate mock={API_MOCK}>
              <Root />
            </SetupGate>
          </Gate>
        </KeyGate>
        <Toaster position="bottom-right" richColors closeButton />
      </RoleProvider>
    </QueryClientProvider>
  </StrictMode>,
);
