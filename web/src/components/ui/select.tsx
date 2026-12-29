import * as Menu from "@radix-ui/react-dropdown-menu";
import { Check, ChevronDown } from "lucide-react";
import { useId } from "react";
import { cn } from "@/lib/utils";

/**
 * Choose one of a few values. The list is the page's own (a browser's native list ignores the page's
 * font and may cover the field): it opens under the box, as wide as the box, with the choice ticked.
 */
export function Select<T extends string>(props: {
  /** The field's name, for a screen reader and the tests. */
  label: string;
  value: T;
  onChange: (value: T) => void;
  options: readonly (readonly [value: T, text: string])[];
  className?: string;
}) {
  const now = useId();
  return (
    <Menu.Root>
      <Menu.Trigger
        aria-label={props.label}
        aria-describedby={now}
        value={props.value}
        className={cn(
          "group flex h-9 w-full items-center justify-between gap-2 rounded-md border border-border bg-background px-3 " +
            "text-left text-sm text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
          props.className,
        )}
      >
        <span id={now} className="truncate">
          {props.options.find(([value]) => value === props.value)?.[1]}
        </span>
        <ChevronDown
          aria-hidden="true"
          className="size-4 shrink-0 text-muted-foreground group-data-[state=open]:rotate-180"
        />
      </Menu.Trigger>
      <Menu.Portal>
        <Menu.Content
          align="start"
          sideOffset={4}
          aria-label={props.label}
          className={
            "z-50 max-h-[var(--radix-dropdown-menu-content-available-height)] overflow-y-auto rounded-md border " +
            "min-w-[var(--radix-dropdown-menu-trigger-width)] border-border bg-background p-1 text-foreground shadow-md"
          }
        >
          <Menu.RadioGroup value={props.value} onValueChange={(value) => props.onChange(value as T)}>
            {props.options.map(([value, text]) => (
              <Menu.RadioItem
                key={value}
                value={value}
                data-value={value}
                className="flex cursor-default select-none items-center justify-between gap-3 rounded-sm px-2 py-1.5 text-sm outline-none focus:bg-muted"
              >
                {text}
                <Menu.ItemIndicator>
                  <Check className="size-4" />
                </Menu.ItemIndicator>
              </Menu.RadioItem>
            ))}
          </Menu.RadioGroup>
        </Menu.Content>
      </Menu.Portal>
    </Menu.Root>
  );
}
