// Ask FinHive as a side panel on the real API (lane ASK-WEB, Q197). A question box, the answer, thumbs
// (and "What's missing?" on a thumbs down), and, when the question asked for a change, a PROPOSAL
// card: the change waits as a pending approval and nothing in the ledger has moved. Only the owner
// sees Confirm and Cancel; a bookkeeper is told it waits for the owner; a viewer is only ever
// answered. The words of every failure are fixed (askText.ts): the server's text is never shown.
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { MessageSquare, ThumbsDown, ThumbsUp, X } from "lucide-react";
import { useState, type FormEvent, type KeyboardEvent } from "react";
import { toast } from "sonner";
import { rateTurn } from "@/api/account";
import { askQuestion, decideProposal, getAskStatus } from "@/api/ask";
import { ApiError } from "@/api/client";
import { ASK_QUESTION_MAX, FEEDBACK_NOTE_MAX, type AskProposal, type AskResponse, type Rating } from "@/api/types";
import { Button } from "@/components/ui/button";
import { fieldLines } from "@/features/approvals/ChangeTable";
import { approvalsKey } from "@/features/approvals/useApprovals";
import { depositsKey, securitiesKey } from "@/features/securities/useSecurities";
import { cn, formatDate, formatInr } from "@/lib/utils";
import {
  decisionFailure,
  failureOf,
  NOT_SET_UP,
  PROPOSAL_CANCELLED,
  PROPOSAL_CONFIRMED,
  PROPOSAL_NOTHING_CHANGED,
  PROPOSAL_WAITING_OWNER,
  THINKING,
} from "./askText";

type ProposalState = "waiting" | "deciding" | "confirmed" | "cancelled";

interface Entry {
  key: number;
  question: string;
  answer: AskResponse;
  rating: Rating | null;
  asking: boolean; // the "What's missing?" box is open
  note: string;
  sending: boolean;
  proposal: ProposalState;
  decisionError: string | null;
  stale: boolean; // the confirm was refused as out of date: offer to ask again
}

export function AskPanel({ onClose }: { onClose: () => void }) {
  const client = useQueryClient();
  const [entries, setEntries] = useState<Entry[]>([]);
  const [text, setText] = useState("");
  const [thinking, setThinking] = useState(false);
  const [askFailure, setFailure] = useState<string | null>(null);
  const [limited, setBlocked] = useState(false); // no key, or a daily or monthly limit: asking cannot work now
  // Read when the panel opens, so nobody types a question that cannot run. Unknown means "try".
  const status = useQuery({ queryKey: ["ask-status"], queryFn: getAskStatus, retry: false, staleTime: 0 });
  const notSetUp = status.data?.set_up === false;
  const failure = askFailure ?? (notSetUp ? NOT_SET_UP : null);
  const blocked = limited || notSetUp;

  const patch = (key: number, change: Partial<Entry>) =>
    setEntries((all) => all.map((e) => (e.key === key ? { ...e, ...change } : e)));

  async function ask(event?: FormEvent) {
    event?.preventDefault();
    const question = text.trim();
    if (!question || thinking || blocked) return;
    await submit(question, true);
  }

  async function submit(question: string, fromBox: boolean) {
    setThinking(true);
    setFailure(null);
    try {
      const answer = await askQuestion(question);
      setEntries((all) => [
        ...all,
        {
          key: all.length,
          question,
          answer,
          rating: null,
          asking: false,
          note: "",
          sending: false,
          proposal: "waiting",
          decisionError: null,
          stale: false,
        },
      ]);
      if (fromBox) setText("");
      // the change Ask FinHive drafted is now a pending approval: the queue and its counts are stale
      if (answer.proposal) void client.invalidateQueries({ queryKey: approvalsKey });
    } catch (error) {
      const why = failureOf(error);
      setFailure(why.text);
      setBlocked(why.blocked);
    } finally {
      setThinking(false);
    }
  }

  function onKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      void ask();
    }
  }

  async function rate(entry: Entry, rating: Rating, note: string | null) {
    patch(entry.key, { sending: true });
    try {
      await rateTurn(entry.answer.turn_id, { rating, note });
      patch(entry.key, { rating, asking: false, sending: false });
      toast.success(rating === "up" ? "Thanks for the thumbs up." : "Thanks. Your feedback was saved.");
    } catch (error) {
      patch(entry.key, { sending: false });
      toast.error(
        error instanceof ApiError && error.code === "not_found"
          ? "That answer cannot be rated."
          : "Your feedback was not saved.",
      );
    }
  }

  async function decide(entry: Entry, proposal: AskProposal, action: "confirm" | "cancel") {
    patch(entry.key, { proposal: "deciding", decisionError: null, stale: false });
    try {
      await decideProposal(entry.answer.turn_id, proposal, action);
      patch(entry.key, { proposal: action === "confirm" ? "confirmed" : "cancelled" });
      // a confirmed change moved securities and decided the approval; a cancelled one only decided it
      void client.invalidateQueries({ queryKey: approvalsKey });
      const changed = proposal.list_name === "deposits" ? depositsKey : securitiesKey;
      if (action === "confirm") void client.invalidateQueries({ queryKey: changed });
    } catch (error) {
      patch(entry.key, {
        proposal: "waiting",
        decisionError: decisionFailure(error),
        stale: error instanceof ApiError && error.code === "edit_conflict",
      });
    }
  }

  // The proposal is out of date (the security or the proposal moved on): drop it, then ask the same
  // question again so the new proposal is made from the security as it is now.
  async function askAgain(entry: Entry, proposal: AskProposal) {
    if (thinking || blocked) return;
    try {
      await decideProposal(entry.answer.turn_id, proposal, "cancel");
      patch(entry.key, { proposal: "cancelled", decisionError: null, stale: false });
      void client.invalidateQueries({ queryKey: approvalsKey });
    } catch {
      // already decided or changed in Approvals: asking again is still right, the answer will say
    }
    await submit(entry.question, false);
  }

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
        {entries.length === 0 && !failure ? (
          <p className="text-xs text-muted-foreground">
            Ask about the securities and the deposits, or ask for a change. A change is only ever a proposal: nothing
            moves until it is confirmed. Each question is answered on its own, so give the full name and say securities
            or deposits each time.
          </p>
        ) : null}

        {entries.map((entry) => (
          <article key={entry.key} className="flex flex-col gap-2 rounded-md border border-border p-3 text-sm">
            <p className="font-medium">{entry.question}</p>
            <p className="whitespace-pre-wrap">{entry.answer.answer}</p>

            {entry.answer.proposal ? (
              <ProposalCard
                proposal={entry.answer.proposal}
                canConfirm={entry.answer.can_confirm}
                state={entry.proposal}
                error={entry.decisionError}
                stale={entry.stale}
                onDecide={(action) => void decide(entry, entry.answer.proposal!, action)}
                onAskAgain={() => void askAgain(entry, entry.answer.proposal!)}
              />
            ) : null}

            {entry.answer.outcome === "answered" ? (
              <Feedback entry={entry} patch={patch} rate={rate} />
            ) : (
              <p className="text-xs text-muted-foreground">This answer cannot be rated: only answered turns can.</p>
            )}
          </article>
        ))}

        {thinking ? (
          <p role="status" className="text-sm text-muted-foreground">
            {THINKING}
          </p>
        ) : null}
        {failure ? (
          <p role="alert" className="rounded-md border border-destructive p-3 text-sm text-destructive">
            {failure}
          </p>
        ) : null}
      </div>

      <form onSubmit={(e) => void ask(e)} className="flex shrink-0 flex-col gap-2 border-t border-border p-4">
        <label htmlFor="ask-question" className="text-xs text-muted-foreground">
          Ask a question or give a task
        </label>
        <textarea
          id="ask-question"
          value={text}
          maxLength={ASK_QUESTION_MAX}
          rows={3}
          disabled={blocked}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={onKeyDown}
          className="w-full resize-none rounded-md border border-border bg-background p-3 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-40"
        />
        <div className="flex items-center justify-between gap-2">
          <span className="text-xs text-muted-foreground">
            {text.length} / {ASK_QUESTION_MAX}
          </span>
          <Button type="submit" size="sm" disabled={thinking || blocked || text.trim() === ""}>
            Ask
          </Button>
        </div>
      </form>
    </aside>
  );
}

function ProposalCard({
  proposal,
  canConfirm,
  state,
  error,
  stale,
  onDecide,
  onAskAgain,
}: {
  proposal: AskProposal;
  canConfirm: boolean;
  state: ProposalState;
  error: string | null;
  stale: boolean;
  onDecide: (action: "confirm" | "cancel") => void;
  onAskAgain: () => void;
}) {
  const busy = state === "deciding";
  return (
    <section aria-label="Proposed change" className="flex flex-col gap-2 rounded-md border border-border bg-muted p-3">
      <h3 className="text-xs font-semibold">Proposed change</h3>
      <ul className="flex flex-col gap-1 text-xs">
        {proposal.records.map((record, index) => (
          <li key={record.id ?? index} className="flex flex-wrap justify-between gap-x-2">
            <span>
              {proposal.list_name === "deposits"
                ? record.reference_id
                  ? `Deposit ${record.reference_id}`
                  : "New deposit"
                : record.reference_id
                  ? `Security ${record.reference_id}`
                  : "New security"}{" "}
              · <span className="person-name">{record.borrower_name}</span>
            </span>
            <span className="text-muted-foreground">
              {formatInr(record.amount)}
              {record.post_extension_due_date || record.due_date
                ? ` · due ${formatDate(record.post_extension_due_date ?? record.due_date)}`
                : ""}
            </span>
            {proposal.mode === "Create" || proposal.mode === "Update" ? (
              <ul className="w-full text-muted-foreground">
                {fieldLines(proposal.mode, record)
                  .filter((text) => !/^(Borrower|Amount|Due date):/.test(text))
                  .map((text) => (
                    <li key={text}>{text}</li>
                  ))}
              </ul>
            ) : null}
          </li>
        ))}
      </ul>
      {state === "confirmed" ? <p role="status">{PROPOSAL_CONFIRMED}</p> : null}
      {state === "cancelled" ? <p role="status">{PROPOSAL_CANCELLED}</p> : null}
      {state === "waiting" || state === "deciding" ? (
        canConfirm ? (
          <>
            <p className="text-xs text-muted-foreground">{PROPOSAL_NOTHING_CHANGED}</p>
            <div className="flex gap-2">
              <Button size="sm" disabled={busy} onClick={() => onDecide("confirm")}>
                Confirm
              </Button>
              <Button size="sm" variant="outline" disabled={busy} onClick={() => onDecide("cancel")}>
                Cancel
              </Button>
            </div>
          </>
        ) : (
          <p className="text-xs text-muted-foreground">{PROPOSAL_WAITING_OWNER}</p>
        )
      ) : null}
      {error ? (
        <p role="alert" className="text-xs text-destructive">
          {error}
        </p>
      ) : null}
      {stale && state === "waiting" ? (
        <div>
          <Button size="sm" variant="outline" onClick={onAskAgain}>
            Ask again
          </Button>
        </div>
      ) : null}
    </section>
  );
}

function Feedback({
  entry,
  patch,
  rate,
}: {
  entry: Entry;
  patch: (key: number, change: Partial<Entry>) => void;
  rate: (entry: Entry, rating: Rating, note: string | null) => Promise<void>;
}) {
  const noteId = `note-${entry.key}`;
  return (
    <>
      <div className="flex items-center gap-1">
        <Button
          size="icon"
          variant={entry.rating === "up" ? "default" : "ghost"}
          aria-label="Good answer"
          aria-pressed={entry.rating === "up"}
          disabled={entry.sending}
          onClick={() => void rate(entry, "up", null)}
        >
          <ThumbsUp />
        </Button>
        <Button
          size="icon"
          variant={entry.rating === "down" || entry.asking ? "default" : "ghost"}
          aria-label="Poor answer"
          aria-pressed={entry.rating === "down"}
          disabled={entry.sending}
          onClick={() => patch(entry.key, { asking: true })}
        >
          <ThumbsDown />
        </Button>
        {entry.rating ? <span className="ml-2 text-xs text-muted-foreground">Rated</span> : null}
      </div>
      {entry.asking ? (
        <div className="flex flex-col gap-2">
          <label className="text-xs text-muted-foreground" htmlFor={noteId}>
            What&apos;s missing? (optional)
          </label>
          <textarea
            id={noteId}
            value={entry.note}
            maxLength={FEEDBACK_NOTE_MAX}
            rows={3}
            onChange={(e) => patch(entry.key, { note: e.target.value })}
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
              <Button size="sm" variant="outline" onClick={() => patch(entry.key, { asking: false })}>
                Cancel
              </Button>
              <Button
                size="sm"
                disabled={entry.sending}
                onClick={() => void rate(entry, "down", entry.note.trim() || null)}
              >
                Send
              </Button>
            </div>
          </div>
        </div>
      ) : null}
    </>
  );
}
