import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { EditBatcher } from "./editBatcher";

type Change = Record<string, unknown>;

beforeEach(() => vi.useFakeTimers());
afterEach(() => vi.useRealTimers());

function recorder() {
  const sent: { key: string; change: Change }[] = [];
  let release: () => void = () => {};
  const sender = {
    send: vi.fn((key: string, change: Change) => {
      sent.push({ key, change });
      return new Promise<void>((resolve) => (release = resolve));
    }),
  };
  return { sent, sender, release: () => release() };
}

describe("EditBatcher", () => {
  it("merges edits to one security within the delay into one request", async () => {
    const { sent, sender, release } = recorder();
    const batcher = new EditBatcher<Change>(sender, 400);
    batcher.add("2026_04_001", { amount: 10 });
    batcher.add("2026_04_001", { borrower_name: "x" });
    batcher.add("2026_04_001", { amount: 20 });
    await vi.advanceTimersByTimeAsync(400);
    expect(sent).toEqual([{ key: "2026_04_001", change: { amount: 20, borrower_name: "x" } }]);
    release();
  });

  it("sends nothing before the delay (no request per keystroke)", async () => {
    const { sender } = recorder();
    const batcher = new EditBatcher<Change>(sender, 400);
    batcher.add("a", { amount: 1 });
    await vi.advanceTimersByTimeAsync(399);
    expect(sender.send).not.toHaveBeenCalled();
  });

  it("never has two requests in flight for one security", async () => {
    const { sent, sender, release } = recorder();
    const batcher = new EditBatcher<Change>(sender, 400);
    batcher.add("a", { amount: 1 });
    await vi.advanceTimersByTimeAsync(400);
    batcher.add("a", { amount: 2 });
    await vi.advanceTimersByTimeAsync(400);
    expect(sent).toHaveLength(1); // the second waits for the first answer
    release();
    await vi.advanceTimersByTimeAsync(0);
    expect(sent.map((s) => s.change)).toEqual([{ amount: 1 }, { amount: 2 }]);
    release();
  });

  it("keeps securities independent", async () => {
    const { sent, sender } = recorder();
    const batcher = new EditBatcher<Change>(sender, 400);
    batcher.add("a", { amount: 1 });
    batcher.add("b", { amount: 2 });
    await vi.advanceTimersByTimeAsync(400);
    expect(sent.map((s) => s.key).sort()).toEqual(["a", "b"]);
  });

  it("flushAll sends queued edits at once", async () => {
    const { sent, sender, release } = recorder();
    const batcher = new EditBatcher<Change>(sender, 400);
    batcher.add("a", { amount: 1 });
    const done = batcher.flushAll();
    expect(sent).toEqual([{ key: "a", change: { amount: 1 } }]);
    release();
    await done;
    expect(batcher.hasPending()).toBe(false);
  });
});
