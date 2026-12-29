import { useQuery } from "@tanstack/react-query";
import { useEffect } from "react";
import { getPreferences } from "@/api/account";
import { applyStatusColours, applyTextSizes, applyTheme } from "./preferences";

export const preferencesKey = ["preferences"] as const;

export function usePreferences() {
  return useQuery({ queryKey: preferencesKey, queryFn: getPreferences });
}

/**
 * Applies what was saved. A person with no row (row_version 0) reads the server's default theme,
 * "dark"; that is a default, not a choice, so the page keeps following the system until they save.
 */
export function useApplySavedPreferences(): void {
  const { data } = usePreferences();
  useEffect(() => {
    if (!data) return;
    applyTextSizes(data);
    if (data.row_version === 0) return;
    applyTheme(data.theme ?? null);
    applyStatusColours(data.status_colours ?? {});
  }, [data]);
}
