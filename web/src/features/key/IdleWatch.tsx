// Q243: FinHive forgets the key after 15 minutes with nobody at the page. The server counts; this
// tells it that somebody is there, and says so one minute before the time is up.
import { useEffect } from "react";
import { toast } from "sonner";
import { noteActivity } from "@/api/key";
import { TEXT } from "./keyText";
import { useKeyState } from "./useKeyState";

const EVENTS = ["pointerdown", "pointermove", "keydown", "wheel", "touchstart"] as const;
const CHECK_MS = 20_000;
const WARNING = "idle-warning";

export function IdleWatch({ enabled }: { enabled: boolean }) {
  const state = useKeyState(enabled).data;
  const canLock = enabled && state?.state === "open" && state.can_lock === true;
  const idleMs = (state?.idle_minutes ?? 15) * 60_000;

  useEffect(() => {
    if (!canLock) return;
    let last = Date.now();
    let told = 0;
    let warned = false;
    const tell = () => {
      told = Date.now();
      noteActivity().catch(() => undefined); // locked or signed out: the page finds out by itself
    };
    const seen = () => {
      last = Date.now();
      if (!warned) return;
      warned = false;
      toast.dismiss(WARNING);
      tell();
    };
    const check = () => {
      if (last > told) tell();
      if (!warned && Date.now() - last >= idleMs - 60_000) {
        warned = true;
        toast.warning(TEXT.idleWarning, { id: WARNING, duration: Infinity });
      }
    };
    tell();
    EVENTS.forEach((name) => window.addEventListener(name, seen, { passive: true, capture: true }));
    const timer = window.setInterval(check, CHECK_MS);
    return () => {
      EVENTS.forEach((name) => window.removeEventListener(name, seen, { capture: true }));
      window.clearInterval(timer);
      toast.dismiss(WARNING);
    };
  }, [canLock, idleMs]);
  return null;
}
