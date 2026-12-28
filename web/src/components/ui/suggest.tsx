// A text box that suggests known values under the field, in the app's own list and font (Q236), never the
// browser's. It only suggests: any other text may be typed. The list opens on typing or the down arrow,
// not on focus, and Enter takes a value only after an arrow key chose one, so Enter still saves a form.
import { forwardRef, useId, useState } from "react";
import { cn } from "@/lib/utils";
import { Input } from "./input";

const MOST = 6;

/** Values that begin with the text come first, then values with a later word that does. */
export function suggestionsFor(text: string, known: readonly string[]): string[] {
  const wanted = text.trim().toLowerCase();
  if (!wanted) return known.slice(0, MOST);
  const lower = known.map((value) => [value, value.toLowerCase()] as const);
  const first = lower.filter(([, v]) => v.startsWith(wanted));
  const later = lower.filter(([, v]) => !v.startsWith(wanted) && v.includes(` ${wanted}`));
  const found = [...first, ...later].map(([value]) => value).slice(0, MOST);
  return found.length === 1 && found[0]!.toLowerCase() === wanted ? [] : found; // nothing left to suggest
}

export const SuggestField = forwardRef<
  HTMLInputElement,
  { label: string; value: string; known: readonly string[]; onChange: (value: string) => void; className?: string }
>(({ label, value, known, onChange, className }, ref) => {
  const id = useId();
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(-1);
  const found = open ? suggestionsFor(value, known) : [];
  const shown = found.length > 0;

  const close = () => {
    setOpen(false);
    setActive(-1);
  };
  const take = (text: string) => {
    onChange(text);
    close();
  };

  return (
    <div className="relative grid gap-1 self-end text-sm">
      <label htmlFor={id} className="text-muted-foreground">
        {label}
      </label>
      <Input
        ref={ref}
        id={id}
        className={className}
        role="combobox"
        aria-autocomplete="list"
        aria-expanded={shown}
        aria-controls={`${id}-list`}
        aria-activedescendant={shown && active >= 0 ? `${id}-${active}` : undefined}
        autoComplete="off"
        value={value}
        onChange={(e) => {
          onChange(e.target.value);
          setActive(-1);
          setOpen(e.target.value.trim() !== "");
        }}
        onBlur={close}
        onKeyDown={(e) => {
          if (e.key === "ArrowDown" || e.key === "ArrowUp") {
            e.preventDefault();
            if (!shown) return setOpen(true);
            const step = e.key === "ArrowDown" ? 1 : -1;
            setActive((now) => (now < 0 && step < 0 ? found.length - 1 : (now + step + found.length) % found.length));
          } else if (e.key === "Enter" && shown && active >= 0) {
            e.preventDefault();
            take(found[active]!);
          } else if (e.key === "Escape") close(); // the dialog leaves this Escape to an open list
        }}
      />
      {shown ? (
        <ul
          id={`${id}-list`}
          role="listbox"
          aria-label={label}
          className="absolute inset-x-0 top-full z-10 mt-1 rounded-md border border-border bg-background p-1 shadow-lg"
        >
          {found.map((text, i) => (
            <li
              key={text}
              id={`${id}-${i}`}
              role="option"
              aria-selected={i === active}
              // mouse down, not click: the box would lose the focus first and close the list
              onMouseDown={(e) => {
                e.preventDefault();
                take(text);
              }}
              className={cn(
                "cursor-pointer break-words rounded-sm px-2 py-1.5 hover:bg-muted",
                i === active && "bg-muted",
                className,
              )}
            >
              {text}
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  );
});
SuggestField.displayName = "SuggestField";
