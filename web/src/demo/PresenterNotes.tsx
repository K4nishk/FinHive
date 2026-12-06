// The presenter strip: one small note per screen on show. It renders nothing unless the owner has
// switched "Presenter notes" on, so a client looking at the screen never sees it.
import { PRESENTER_NOTES } from "./noteText";

export function PresenterNotes({ screens }: { screens: string[] }) {
  const notes = screens.flatMap((id) => (PRESENTER_NOTES[id] ? [[id, PRESENTER_NOTES[id]!] as const] : []));
  if (notes.length === 0) return null;
  return (
    <section
      aria-label="Presenter notes"
      className="max-h-40 shrink-0 space-y-2 overflow-y-auto border-b border-border bg-muted px-4 py-2 text-xs"
    >
      {notes.map(([id, note]) => (
        <div key={id} className="grid gap-1 md:grid-cols-2 md:gap-4">
          <p>
            <span className="font-semibold">Real{notes.length > 1 ? ` (${id})` : ""}: </span>
            {note.real}
          </p>
          <p className="text-muted-foreground">
            <span className="font-semibold text-foreground">Mocked or guessed: </span>
            {note.mocked}
          </p>
        </div>
      ))}
    </section>
  );
}
