// The size of the values and of the headings on the tabs: each person's own choice, kept on the
// server, so it follows them to the next sign-in. A click shows and saves it at once.
import { useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { putPreferences } from "@/api/account";
import { ApiError } from "@/api/client";
import type { Preferences } from "@/api/types";
import { Button } from "@/components/ui/button";
import { TEXT_SIZES, type TextSize as Size } from "./preferences";
import { preferencesKey, usePreferences } from "./usePreferences";

const ROWS = [
  ["value_size", "Values", "The entries in the lists and reports"],
  ["heading_size", "Headings", "The column names and titles"],
] as const;

export function TextSize() {
  const client = useQueryClient();
  const saved = usePreferences().data;
  if (!saved) return null;

  async function choose(row: "value_size" | "heading_size", size: Size) {
    const before = client.getQueryData<Preferences>(preferencesKey)!;
    if ((before[row] ?? "normal") === size) return;
    // A person who never chose a theme keeps following the system: "dark" is only the server's default.
    const theme = before.row_version === 0 ? null : (before.theme ?? null);
    const next = { ...before, theme, [row]: size };
    client.setQueryData(preferencesKey, next);
    try {
      const { status_colours, value_size, heading_size } = next;
      const answer = await putPreferences(before, { theme, status_colours, value_size, heading_size });
      client.setQueryData(preferencesKey, answer);
    } catch (error) {
      client.setQueryData(preferencesKey, before);
      if (error instanceof ApiError && error.code === "edit_conflict") {
        await client.invalidateQueries({ queryKey: preferencesKey });
        toast.error("Your settings changed in another window. Choose the size again.");
      } else toast.error("The text size was not saved.");
    }
  }

  return (
    <div className="flex max-w-xl flex-col gap-3">
      <h2 className="text-base font-semibold">Text size</h2>
      {ROWS.map(([row, name, hint]) => (
        <div key={row} className="flex flex-col gap-1">
          <p className="text-sm">
            <span className="font-medium">{name}</span> <span className="text-muted-foreground">{hint}</span>
          </p>
          <div role="group" aria-label={`Size of ${name.toLowerCase()}`} className="flex flex-wrap gap-2">
            {(Object.keys(TEXT_SIZES) as Size[]).map((size) => {
              const on = (saved[row] ?? "normal") === size;
              return (
                <Button
                  key={size}
                  size="sm"
                  variant={on ? "default" : "outline"}
                  aria-pressed={on}
                  onClick={() => void choose(row, size)}
                >
                  {TEXT_SIZES[size].label}
                </Button>
              );
            })}
          </div>
        </div>
      ))}
      <p className="text-sm text-muted-foreground">Only for you, on every tab. Printed reports keep their size.</p>
    </div>
  );
}
