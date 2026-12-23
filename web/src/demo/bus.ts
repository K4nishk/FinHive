// How the demo panel reaches into a screen. A screen registers a handler for its name; a demo step
// calls it with a command ("securities", "edit"). The call waits for the screen to mount, so a step can
// switch screen and act on it in one go. Nothing here knows about securities or the server.
import { useEffect, useRef } from "react";

export type DemoTarget = "securities" | "approvals" | "reports" | "import" | "ask" | "preferences";
type Handler = (command: string, arg?: unknown) => unknown | Promise<unknown>;

const handlers = new Map<DemoTarget, Handler>();

/** Scales every pause in a demo run. Tests set 0; the page runs at 1. */
let pace = 1;
export function setDemoPace(scale: number): void {
  pace = scale;
}
export const hold = (ms: number): Promise<void> => new Promise((resolve) => setTimeout(resolve, ms * pace));

export function registerDemoTarget(target: DemoTarget, handler: Handler): () => void {
  handlers.set(target, handler);
  return () => {
    if (handlers.get(target) === handler) handlers.delete(target);
  };
}

/** Runs a command on a screen, waiting up to `waitMs` for the screen to be on show. */
export async function callDemo(target: DemoTarget, command: string, arg?: unknown, waitMs = 8000): Promise<unknown> {
  const started = Date.now();
  while (!handlers.has(target)) {
    if (Date.now() - started > waitMs) throw new Error(`The ${target} screen did not open.`);
    await new Promise((resolve) => setTimeout(resolve, 40));
  }
  return handlers.get(target)!(command, arg);
}

/** A screen offers its demo commands for as long as it is on show. */
export function useDemoTarget(target: DemoTarget, handler: Handler | null): void {
  const latest = useRef(handler);
  latest.current = handler;
  useEffect(() => {
    if (!latest.current) return; // not the demo (the real API): nothing to offer
    return registerDemoTarget(target, (command, arg) => latest.current?.(command, arg));
  }, [target]);
}

/** Polls until `read()` gives a value (a list that has loaded, a dialog that has opened). */
export async function until<T>(read: () => T | null | undefined | false, what: string, waitMs = 8000): Promise<T> {
  const started = Date.now();
  for (;;) {
    const value = read();
    if (value) return value;
    if (Date.now() - started > waitMs) throw new Error(`${what} did not appear.`);
    await new Promise((resolve) => setTimeout(resolve, 40));
  }
}
