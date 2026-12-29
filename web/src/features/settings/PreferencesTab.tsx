// Your preferences: the theme and one colour pair per security status. Changes show on the grid at
// once; "Save" keeps them (PUT /api/me/preferences, first save with If-Match "v0"). Every role has
// its own preferences.
import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { putPreferences } from "@/api/account";
import { ApiError } from "@/api/client";
import { SECURITY_STATUSES, type SecurityStatus, type StatusColour, type StatusColours } from "@/api/types";
import { Button } from "@/components/ui/button";
import { hold, until, useDemoTarget } from "@/demo/bus";
import { cn } from "@/lib/utils";
import { applyStatusColours, applyTheme, readTokenColours, type ColourDraft } from "./preferences";
import { preferencesKey, usePreferences } from "./usePreferences";

type Theme = "light" | "dark";
const systemTheme = (): Theme =>
  typeof matchMedia === "function" && matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";

export function PreferencesTab() {
  const client = useQueryClient();
  const saved = usePreferences();
  const [theme, setTheme] = useState<Theme | null>(null); // null: follow the system
  const [overrides, setOverrides] = useState<StatusColours>({});
  const [defaults, setDefaults] = useState<ColourDraft>(() => readTokenColours());
  const [busy, setBusy] = useState(false);
  const loaded = useRef(false);
  const savedRef = useRef(saved.data);
  savedRef.current = saved.data;

  // Start from what is saved.
  useEffect(() => {
    if (!saved.data || loaded.current) return;
    loaded.current = true;
    if (saved.data.row_version > 0) {
      setTheme(saved.data.theme ?? null);
      setOverrides(saved.data.status_colours ?? {});
    }
  }, [saved.data]);

  // Show the draft at once; read the theme's own colours for the statuses left alone.
  useEffect(() => {
    applyTheme(theme);
    applyStatusColours(overrides);
    setDefaults(readTokenColours());
  }, [theme, overrides]);

  // Leaving the tab without saving puts the saved look back.
  useEffect(
    () => () => {
      const data = savedRef.current;
      const kept = data && data.row_version > 0;
      applyTheme(kept ? (data.theme ?? null) : null);
      applyStatusColours(kept ? (data.status_colours ?? {}) : {});
    },
    [],
  );

  const effective = (status: SecurityStatus): StatusColour => ({ ...defaults[status], ...(overrides[status] ?? {}) });
  const change = (status: SecurityStatus, patch: Partial<StatusColour>) =>
    setOverrides((o) => ({ ...o, [status]: { ...effective(status), ...patch } }));

  async function save() {
    if (!saved.data) return;
    setBusy(true);
    try {
      const next = await putPreferences(saved.data, {
        value_size: saved.data.value_size,
        heading_size: saved.data.heading_size,
        theme: theme ?? systemTheme(),
        status_colours: overrides,
      });
      client.setQueryData(preferencesKey, next);
      setTheme(next.theme ?? null);
      toast.success("Preferences saved.");
    } catch (error) {
      toast.error(
        error instanceof ApiError && error.code === "edit_conflict"
          ? "Your preferences changed somewhere else. Reload to see them."
          : "Your preferences were not saved.",
      );
    } finally {
      setBusy(false);
    }
  }

  // The guided demo's command: pick a new colour for Overdue, then Save, as a person would.
  const live = useRef({ saved: saved.data, overrides, change, save });
  live.current = { saved: saved.data, overrides, change, save };
  useDemoTarget("preferences", async (command) => {
    if (command !== "recolour") throw new Error(`Unknown demo command ${command}`);
    await until(() => live.current.saved, "Your preferences");
    live.current.change("Overdue", { background: "#0e7490", text: "#ffffff", bold: true });
    await until(() => live.current.overrides.Overdue, "The new colour");
    await hold(2200);
    await live.current.save();
  });

  return (
    <section className="flex h-full min-h-0 flex-col gap-6 overflow-y-auto p-4">
      <div className="flex flex-col gap-2">
        <h2 className="text-base font-semibold">Theme</h2>
        <div className="flex gap-2" role="radiogroup" aria-label="Theme">
          {(["light", "dark"] as const).map((t) => (
            <Button
              key={t}
              role="radio"
              aria-checked={(theme ?? systemTheme()) === t}
              variant={(theme ?? systemTheme()) === t ? "default" : "outline"}
              onClick={() => setTheme(t)}
            >
              {t === "light" ? "Light" : "Dark"}
            </Button>
          ))}
        </div>
      </div>

      <div className="flex flex-col gap-2">
        <h2 className="text-base font-semibold">Status colours</h2>
        <p className="text-sm text-muted-foreground">
          They apply to the Status column on the Securities grid as you change them.
        </p>
        <ul className="flex flex-col gap-2">
          {SECURITY_STATUSES.map((status) => {
            const colour = effective(status);
            return (
              <li
                key={status}
                className="flex flex-wrap items-center gap-3 rounded-md border border-border p-3 text-sm"
              >
                <span className={cn("chip w-24 justify-center", `status-${status.toLowerCase()}`)}>{status}</span>
                <label className="flex items-center gap-2">
                  <input
                    type="color"
                    className="size-8 rounded-md border border-border bg-background"
                    value={colour.background}
                    onChange={(e) => change(status, { background: e.target.value })}
                    aria-label={`${status} background`}
                  />
                  Background
                </label>
                <label className="flex items-center gap-2">
                  <input
                    type="color"
                    className="size-8 rounded-md border border-border bg-background"
                    value={colour.text}
                    onChange={(e) => change(status, { text: e.target.value })}
                    aria-label={`${status} text`}
                  />
                  Text
                </label>
                <label className="flex items-center gap-2">
                  <input
                    type="checkbox"
                    checked={colour.bold !== false}
                    onChange={(e) => change(status, { bold: e.target.checked })}
                  />
                  Bold
                </label>
              </li>
            );
          })}
        </ul>
      </div>

      <div className="flex gap-2">
        <Button onClick={() => void save()} disabled={busy || !saved.data}>
          Save preferences
        </Button>
        <Button
          variant="outline"
          onClick={() => {
            setTheme(null);
            setOverrides({});
          }}
        >
          Reset to defaults
        </Button>
      </div>
    </section>
  );
}
