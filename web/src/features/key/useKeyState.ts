import { useQuery } from "@tanstack/react-query";
import { ApiError } from "@/api/client";
import { getKeyState, type KeyState } from "@/api/key";

export const keyStateKey = ["key", "state"] as const;

/** A hosted FinHive has no such route (404): its key is in the server's settings, so it is open. */
async function readKeyState(): Promise<KeyState> {
  try {
    return await getKeyState();
  } catch (error) {
    if (error instanceof ApiError && error.status === 404) return { state: "open", reason: null, saved_place: null };
    throw error;
  }
}

/**
 * Is the key in place? Two gates use this, one inside the other. `retryOnMount` is off: after an
 * error the inner gate would ask again as it mounts, the outer one would go back to "Loading..." and
 * take the inner one away, and so on for ever.
 */
export function useKeyState(enabled: boolean) {
  return useQuery({
    queryKey: keyStateKey,
    queryFn: readKeyState,
    enabled,
    retry: false,
    retryOnMount: false,
    staleTime: 30_000,
  });
}
