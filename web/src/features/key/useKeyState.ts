import { useQuery } from "@tanstack/react-query";
import { getKeyState } from "@/api/key";

export const keyStateKey = ["key", "state"] as const;

/** Is the key in place? A hosted FinHive has no such route (404): that reads as "open". */
export function useKeyState(enabled: boolean) {
  return useQuery({ queryKey: keyStateKey, queryFn: getKeyState, enabled, retry: false, staleTime: 30_000 });
}
