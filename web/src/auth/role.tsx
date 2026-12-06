// Who the page is for. On the real API the role is the one `GET /api/me` named at sign-in (the
// server reads it from the membership, never from the page). Only a build or test run on the stand-in
// server (`VITE_API_MOCK=1`) can switch it. What each role may do is the table in permissions.ts
// ("Who may write what"); the server refuses a forbidden write whatever the page shows.
import { createContext, useContext, useState, type ReactNode } from "react";
import { setPrototypeRole } from "@/api/client";
import { API_MOCK } from "@/api/mode";
import type { Role } from "@/api/types";
import { useSession } from "./session";

const RoleContext = createContext<{ role: Role; setRole: (role: Role) => void } | null>(null);

export function RoleProvider({ children }: { children: ReactNode }) {
  const session = useSession();
  const [mockRole, setMockRole] = useState<Role>("owner");
  const role: Role = API_MOCK ? mockRole : (session.role ?? "viewer"); // no role yet: read only
  if (API_MOCK) setPrototypeRole(role); // the stand-in server reads it from a header
  const setRole = API_MOCK ? setMockRole : () => undefined;
  return <RoleContext.Provider value={{ role, setRole }}>{children}</RoleContext.Provider>;
}

export function useRole() {
  const value = useContext(RoleContext);
  if (!value) throw new Error("useRole needs a RoleProvider");
  return value;
}
