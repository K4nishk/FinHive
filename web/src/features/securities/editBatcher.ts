// Cell edits are batched per security (the brief: no request per keystroke; one per burst of edits).
// AG Grid only reports an edit when it stops (Enter, Tab, blur), so a "burst" is several cells of
// one security edited within `delayMs`. Per security, at most one PATCH is in flight: the next batch waits
// for it and then uses the fresh etag, so a batch never races its own earlier batch into a 409.

export interface BatchSender<P> {
  /** Sends one merged change for a security. Resolves when the server has answered (or failed). */
  send(key: string, change: P): Promise<void>;
}

interface Slot<P> {
  pending: P | null;
  timer: ReturnType<typeof setTimeout> | null;
  inFlight: Promise<void> | null;
}

export class EditBatcher<P extends object> {
  private readonly slots = new Map<string, Slot<P>>();

  constructor(
    private readonly sender: BatchSender<P>,
    private readonly delayMs = 400,
  ) {}

  /** Queue one field change for a security. Later values for the same field win. */
  add(key: string, change: P): void {
    const slot = this.slots.get(key) ?? { pending: null, timer: null, inFlight: null };
    slot.pending = { ...(slot.pending ?? ({} as P)), ...change };
    if (slot.timer) clearTimeout(slot.timer);
    slot.timer = setTimeout(() => void this.flush(key), this.delayMs);
    this.slots.set(key, slot);
  }

  /** Send what is queued for a security now (after any request already in flight). */
  async flush(key: string): Promise<void> {
    const slot = this.slots.get(key);
    if (!slot) return;
    if (slot.timer) clearTimeout(slot.timer);
    slot.timer = null;
    if (slot.inFlight) await slot.inFlight;
    const change = slot.pending;
    if (!change) return;
    slot.pending = null;
    const request = this.sender.send(key, change).finally(() => {
      if (slot.inFlight === request) slot.inFlight = null;
      if (!slot.pending && !slot.timer && !slot.inFlight) this.slots.delete(key);
    });
    slot.inFlight = request;
    await request;
  }

  /** Send everything queued (on tab change or unmount), so no edit is silently lost. */
  async flushAll(): Promise<void> {
    await Promise.all([...this.slots.keys()].map((key) => this.flush(key)));
  }

  /** Changes queued but not yet sent for a security, so a server reply never overwrites them on screen. */
  pendingFor(key: string): P | null {
    return this.slots.get(key)?.pending ?? null;
  }

  /** Drop what is queued for a security (after a 409: the user's version lost, the server's is shown). */
  discard(key: string): void {
    const slot = this.slots.get(key);
    if (!slot) return;
    if (slot.timer) clearTimeout(slot.timer);
    slot.timer = null;
    slot.pending = null;
  }

  hasPending(): boolean {
    return [...this.slots.values()].some((s) => s.pending || s.inFlight);
  }
}
