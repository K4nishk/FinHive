// Import PANs: the owner picks a sheet with a Party and a PAN column. The server sorts the rows and
// writes nothing; the owner ticks the held rows to save too, then saves them all at once.
import { Download } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { ApiError } from "@/api/client";
import { cancelPans, commitPans } from "@/api/people";
import type { PanImportPreview } from "@/api/types";
import { Button } from "@/components/ui/button";
import { namesCsv, panErrorText, reasonText } from "./panText";

function downloadNames(names: string[]) {
  const url = URL.createObjectURL(new Blob(["\uFEFF", namesCsv(names)], { type: "text/csv" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = "names-not-found.csv";
  link.click();
  URL.revokeObjectURL(url);
}

export function PanImport({ preview, onDone }: { preview: PanImportPreview; onDone: () => void }) {
  const [ticked, setTicked] = useState<number[]>([]);
  const [busy, setBusy] = useState(false);
  const count = preview.ready.length + ticked.length;
  const toggle = (line: number) => setTicked((t) => (t.includes(line) ? t.filter((l) => l !== line) : [...t, line]));

  async function save() {
    setBusy(true);
    try {
      const done = await commitPans(preview.import_id, ticked);
      toast.success(`${done.added} PANs added, ${done.changed} changed, ${done.left_out} left out.`);
      onDone();
    } catch (error) {
      toast.error(panErrorText(error));
      if (error instanceof ApiError && (error.status === 409 || error.status === 404)) onDone();
    } finally {
      setBusy(false);
    }
  }

  function cancel() {
    void cancelPans(preview.import_id).catch(() => undefined);
    onDone();
  }

  return (
    <div
      className="flex flex-col gap-4 rounded-md border border-border p-4 text-sm"
      role="group"
      aria-label="PAN import"
    >
      <p>
        <strong>{preview.ready.length}</strong> ready · <strong>{preview.held.length}</strong> need you ·{" "}
        <strong>{preview.not_found.length}</strong> not found · {preview.already_saved} already saved
        {preview.no_name > 0 ? ` · ${preview.no_name} without a name` : ""}. Nothing is saved yet.
      </p>
      {preview.held.length > 0 ? (
        <ul className="flex flex-col gap-2" aria-label="Rows that need you">
          {preview.held.map((row) => (
            <li key={row.line} className="flex items-start gap-3 rounded-md border border-border p-3">
              <input
                type="checkbox"
                className="mt-1"
                aria-label={`Save line ${row.line}`}
                disabled={!row.can_accept}
                checked={ticked.includes(row.line)}
                onChange={() => toggle(row.line)}
              />
              <div>
                <p>
                  <span className="font-medium">{row.party}</span> · {row.pan_masked ?? "no PAN"} · line {row.line}
                </p>
                <p className="text-muted-foreground">{reasonText(row)}</p>
              </div>
            </li>
          ))}
        </ul>
      ) : null}
      {preview.not_found.length > 0 ? (
        <div className="flex flex-col items-start gap-2">
          <p>These names are in neither list. Their PANs were not kept. Add them by hand if you need them:</p>
          <p className="max-h-32 overflow-y-auto text-muted-foreground">{preview.not_found.join(", ")}</p>
          <Button variant="outline" size="sm" onClick={() => downloadNames(preview.not_found)}>
            <Download /> Download the names
          </Button>
        </div>
      ) : null}
      <div className="flex gap-2">
        <Button disabled={busy || count === 0} onClick={() => void save()}>
          Save {count} {count === 1 ? "PAN" : "PANs"}
        </Button>
        <Button variant="outline" disabled={busy} onClick={cancel}>
          Cancel
        </Button>
      </div>
    </div>
  );
}
