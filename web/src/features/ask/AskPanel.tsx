// Ask FinHive as a side panel: a few canned questions, answered from the mock ledger. Each
// answered turn can be rated: thumbs up, or thumbs down with an optional "What's missing?" note
// (at most 1,000 characters). A turn that did not end answered cannot be rated (the route answers
// 404 for it), so it shows no buttons.
import { MessageSquare, ThumbsDown, ThumbsUp, X } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { rateTurn } from "@/api/account";
import { ApiError } from "@/api/client";
import { askFinHive, CANNED_QUESTIONS, type MockTurn } from "@/api/mockServer";
import { FEEDBACK_NOTE_MAX, type Rating } from "@/api/types";
import { Button } from "@/components/ui/button";
import { hold, useDemoTarget } from "@/demo/bus";
import { cn } from "@/lib/utils";

interface Entry {
  turn: MockTurn;
  rating: Rating | null;
  asking: boolean; // the "What's missing?" box is open
  note: string;
  sending: boolean;
}

export function AskPanel({ onClose }: { onClose: () => void }) {
  const [entries, setEntries] = useState<Entry[]>([]);
  const [thinking, setThinking] = useState<string | null>(null);

  const patch = (id: string, change: Partial<Entry>) =>
    setEntries((all) => all.map((e) => (e.turn.turn_id === id ? { ...e, ...change } : e)));

  async function ask(question: string): Promise<MockTurn> {
    setThinking(question);
    try {
      const turn = await askFinHive(question);
      setEntries((all) => [...all, { turn, rating: null, asking: false, note: "", sending: false }]);
      return turn;
    } finally {
      setThinking(null);
    }
  }

  async function send(id: string, rating: Rating, note: string | null) {
    patch(id, { sending: true });
    try {
      await rateTurn(id, { rating, note });
      patch(id, { rating, asking: false, sending: false });
      toast.success(rating === "up" ? "Thanks for the thumbs up." : "Thanks. Your feedback was saved.");
    } catch (error) {
      patch(id, { sending: false });
      toast.error(
        error instanceof ApiError && error.code === "not_found"
          ? "That answer cannot be rated."
          : "Your feedback was not saved.",
      );
    }
  }

  // The guided demo's command: one answer with a thumbs up, one with a thumbs down and a note.
  useDemoTarget("ask", async (command) => {
    if (command !== "askAndRate") throw new Error(`Unknown demo command ${command}`);
    const first = await ask(CANNED_QUESTIONS[0]);
    await hold(1500);
    await send(first.turn_id, "up", null);
    await hold(1200);
    const second = await ask(CANNED_QUESTIONS[2]);
    await hold(1200);
    patch(second.turn_id, { asking: true });
    await hold(1000);
    patch(second.turn_id, { note: "Please also show each security's due date." });
    await hold(1800);
    await send(second.turn_id, "down", "Please also show each security's due date.");
  });

  return (
    <aside
      aria-label="Ask FinHive"
      className="fixed inset-0 z-40 flex flex-col border-l border-border bg-background md:static md:z-auto md:w-96 md:shrink-0"
    >
      <header className="flex h-12 shrink-0 items-center justify-between border-b border-border px-4">
        <h2 className="flex items-center gap-2 text-sm font-semibold">
          <MessageSquare className="size-4" /> Ask FinHive
        </h2>
        <Button variant="ghost" size="icon" onClick={onClose} aria-label="Close Ask FinHive">
          <X />
        </Button>
      </header>

      <div className="flex min-h-0 flex-1 flex-col gap-4 overflow-y-auto p-4">
        <div className="flex flex-col gap-2">
          <p className="text-xs text-muted-foreground">
            {__DEMO_FILE__
              ? "Questions to try. Here the answers are prepared."
              : "Questions the mock ledger can answer"}
          </p>
          <div className="flex flex-wrap gap-2">
            {CANNED_QUESTIONS.map((q) => (
              <Button key={q} size="sm" variant="outline" disabled={thinking !== null} onClick={() => void ask(q)}>
                {q}
              </Button>
            ))}
          </div>
        </div>

        {entries.map((entry) => (
          <article key={entry.turn.turn_id} className="flex flex-col gap-2 rounded-md border border-border p-3 text-sm">
            <p className="font-medium">{entry.turn.question}</p>
            <p>{entry.turn.answer}</p>
            {entry.turn.state === "answered" ? (
              <div className="flex items-center gap-1">
                <Button
                  size="icon"
                  variant={entry.rating === "up" ? "default" : "ghost"}
                  aria-label="Good answer"
                  aria-pressed={entry.rating === "up"}
                  disabled={entry.sending}
                  onClick={() => void send(entry.turn.turn_id, "up", null)}
                >
                  <ThumbsUp />
                </Button>
                <Button
                  size="icon"
                  variant={entry.rating === "down" || entry.asking ? "default" : "ghost"}
                  aria-label="Poor answer"
                  aria-pressed={entry.rating === "down"}
                  disabled={entry.sending}
                  onClick={() => patch(entry.turn.turn_id, { asking: true })}
                >
                  <ThumbsDown />
                </Button>
                {entry.rating ? <span className="ml-2 text-xs text-muted-foreground">Rated</span> : null}
              </div>
            ) : (
              <p className="text-xs text-muted-foreground">This answer cannot be rated: only answered turns can.</p>
            )}
            {entry.asking ? (
              <div className="flex flex-col gap-2">
                <label className="text-xs text-muted-foreground" htmlFor={`note-${entry.turn.turn_id}`}>
                  What&apos;s missing? (optional)
                </label>
                <textarea
                  id={`note-${entry.turn.turn_id}`}
                  value={entry.note}
                  maxLength={FEEDBACK_NOTE_MAX}
                  rows={3}
                  onChange={(e) => patch(entry.turn.turn_id, { note: e.target.value })}
                  className="w-full resize-none rounded-md border border-border bg-background p-3 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                />
                <div className="flex items-center justify-between gap-2">
                  <span
                    className={cn(
                      "text-xs text-muted-foreground",
                      entry.note.length >= FEEDBACK_NOTE_MAX && "text-destructive",
                    )}
                  >
                    {entry.note.length} / {FEEDBACK_NOTE_MAX}
                  </span>
                  <div className="flex gap-2">
                    <Button size="sm" variant="outline" onClick={() => patch(entry.turn.turn_id, { asking: false })}>
                      Cancel
                    </Button>
                    <Button
                      size="sm"
                      disabled={entry.sending}
                      onClick={() => void send(entry.turn.turn_id, "down", entry.note.trim() || null)}
                    >
                      Send
                    </Button>
                  </div>
                </div>
              </div>
            ) : null}
          </article>
        ))}
        {thinking ? <p className="text-sm text-muted-foreground">Looking at the ledger…</p> : null}
      </div>
    </aside>
  );
}
