// Import, as W-I's routes answer it: choose a CSV, the server (here the stand-in) answers with
// COUNTS and a list of problems (a code, a line and a field; never cell text), then Commit or
// Cancel. New rows apply at once; rows that replace a security wait together in one approval.
// Two buttons, one per list (Q209): a file fills the list it was chosen for and no other.
import { useQueryClient } from "@tanstack/react-query";
import { FileUp, FlaskConical } from "lucide-react";
import { useRef, useState, type DragEvent } from "react";
import { toast } from "sonner";
import { cancelImport, commitImport, createImport } from "@/api/imports";
import { ApiError } from "@/api/client";
import type { ImportCommitResult, ImportCreated, ImportItem, ImportPreview, ImportTarget } from "@/api/types";
import { can } from "@/auth/permissions";
import { useRole } from "@/auth/role";
import { Button } from "@/components/ui/button";
import { hold, until, useDemoTarget } from "@/demo/bus";
import { approvalsKey } from "@/features/approvals/useApprovals";
import { ledgerOf } from "@/features/securities/ledger";
import { depositsKey, securitiesKey, matchesKey, useSecurities } from "@/features/securities/useSecurities";
import { cn } from "@/lib/utils";
import { messageText, warningText } from "./importPreview";

const MAX_BYTES = 5 * 1024 * 1024; // the route's 5 MiB cap

/** What each list is called on this screen. */
const TARGET_NAME: Record<ImportTarget, string> = { securities: "Securities", deposits: "Deposits" };

/** What a refused upload or commit says, from the status and the codes only. */
export function importErrorText(error: unknown): string {
  if (!(error instanceof ApiError)) return "The server could not be reached. Nothing was imported.";
  if (error.status === 403) return "Your role cannot import (403).";
  if (error.status === 413) return "That file is over 5 MB, the most an import accepts.";
  if (error.status === 415) return "The upload must be a file (415).";
  if (error.status === 429) return "Too many previews are waiting. Commit or cancel one first.";
  if (error.code === "import_target_mismatch")
    return "That preview was made for the other list, so nothing was imported. Choose the file again.";
  if (error.status === 409)
    return "The ledger changed since the preview, so nothing was imported. Choose the file again.";
  if (error.status === 404) return "That preview is gone (it expires after 30 minutes). Choose the file again.";
  if (error.status === 422 && error.errors[0]) return messageText(error.errors[0].code);
  return "The file could not be previewed.";
}

/** What a commit says: the list it filled, and the replacements that now wait. */
export function importDoneText(result: ImportCommitResult, target: ImportTarget): string {
  const noun = ledgerOf(target);
  const added = `${result.inserted} new ${result.inserted === 1 ? noun.noun : noun.nouns} added.`;
  const waiting = result.report_id
    ? ` ${result.queued} ${result.queued === 1 ? "replacement waits" : "replacements wait"} for approval as ${result.report_id}.`
    : "";
  return added + waiting + (result.skipped ? ` ${result.skipped} skipped.` : "");
}

export function ImportTab() {
  const { role } = useRole();
  const client = useQueryClient();
  const securities = useSecurities();
  const input = useRef<HTMLInputElement>(null);
  const [name, setName] = useState<string | null>(null);
  const [created, setCreated] = useState<ImportCreated | null>(null);
  const [dragging, setDragging] = useState(false);
  const [busy, setBusy] = useState(false);
  const picking = useRef<ImportTarget>("securities"); // whose button opened the file picker
  const [dropped, setDropped] = useState<File | null>(null); // a dropped file waits for its list

  async function start(filename: string, file: Blob, target: ImportTarget) {
    setBusy(true);
    try {
      const result = await createImport(file, filename, target);
      setName(filename);
      setCreated(result);
    } catch (error) {
      toast.error(importErrorText(error));
    } finally {
      setBusy(false);
    }
  }

  function tooLarge(file: File): boolean {
    if (file.size <= MAX_BYTES) return false;
    toast.error("That file is over 5 MB, the most an import accepts.");
    return true;
  }

  async function readFile(file: File | undefined, target: ImportTarget) {
    if (!file || tooLarge(file)) return;
    setDropped(null);
    await start(file.name, file, target);
  }

  /** The two buttons: a dropped file goes to the list pressed, otherwise the picker opens for it. */
  function choose(target: ImportTarget) {
    if (dropped) {
      void readFile(dropped, target);
      return;
    }
    picking.current = target;
    input.current?.click();
  }

  function onDrop(event: DragEvent) {
    event.preventDefault();
    setDragging(false);
    const file = event.dataTransfer.files[0];
    if (file && !tooLarge(file)) setDropped(file); // nothing is read until a list is chosen
  }

  function reset() {
    setName(null);
    setCreated(null);
    setDropped(null);
    if (input.current) input.current.value = "";
  }

  async function cancel() {
    const id = created?.import_id;
    reset();
    if (id) await cancelImport(id).catch(() => undefined);
  }

  async function commit() {
    if (!created) return;
    setBusy(true);
    try {
      const target = created.target;
      const result = await commitImport(created.import_id, target);
      toast.success(importDoneText(result, target));
      reset();
      await Promise.all([
        client.invalidateQueries({ queryKey: target === "deposits" ? depositsKey : securitiesKey }),
        client.invalidateQueries({ queryKey: matchesKey }),
        client.invalidateQueries({ queryKey: approvalsKey }),
      ]);
    } catch (error) {
      toast.error(importErrorText(error));
      if (error instanceof ApiError && (error.status === 409 || error.status === 404)) reset(); // a preview commits once
    } finally {
      setBusy(false);
    }
  }

  async function loadSample() {
    if (!__API_MOCK__) return; // the sample file is the demo's: not in a real build
    const { buildSampleCsv } = await import("./sample");
    const all = securities.data ?? [];
    const active = all.find((l) => l.status === "Active");
    const archived = all.find((l) => l.status === "Paidoff");
    if (!active || !archived) {
      toast.error("The securities are still loading.");
      return;
    }
    await start(
      "sample.csv",
      new Blob([buildSampleCsv({ active: active.reference_id, archived: archived.reference_id })], {
        type: "text/csv",
      }),
      "securities",
    );
  }

  // The guided demo's commands: the same sample file and the same Commit button as a person's.
  const live = useRef({ created, securities: securities.data, loadSample, commit, reset });
  live.current = { created, securities: securities.data, loadSample, commit, reset };
  useDemoTarget(
    "import",
    __API_MOCK__
      ? async (command) => {
          if (command !== "preview" && command !== "commit") throw new Error(`Unknown demo command ${command}`);
          if (command === "preview" || !live.current.created) {
            live.current.reset();
            await until(() => live.current.securities?.length, "The securities");
            await live.current.loadSample();
            await until(() => live.current.created, "The preview");
            if (command === "commit") await hold(2500);
          }
          if (command === "commit") {
            await live.current.commit();
            await until(() => !live.current.created, "The commit");
          }
        }
      : null,
  );

  const preview = created?.preview ?? null;
  const applying = preview ? preview.total_new + preview.total_replace : 0;

  if (!can(role, "import"))
    return <p className="p-4 text-sm text-muted-foreground">Your role cannot import securities.</p>;

  return (
    <section className="flex h-full min-h-0 flex-col gap-4 overflow-y-auto p-4">
      {!created || !preview ? (
        <>
          <div
            onDragOver={(e) => {
              e.preventDefault();
              setDragging(true);
            }}
            onDragLeave={() => setDragging(false)}
            onDrop={onDrop}
            className={cn(
              "flex flex-col items-center justify-center gap-3 rounded-md border border-dashed border-border p-8 text-center",
              dragging && "bg-muted",
            )}
          >
            <FileUp className="size-8 text-muted-foreground" />
            <p className="text-sm">
              {dropped ? `${dropped.name}: which list is it for?` : "Drop a CSV file here, or choose one for a list."}
            </p>
            <input
              ref={input}
              type="file"
              accept=".csv,text/csv"
              className="sr-only"
              aria-label="Choose a CSV file"
              onChange={(e) => void readFile(e.target.files?.[0], picking.current)}
            />
            <div className="flex flex-wrap justify-center gap-2">
              <Button disabled={busy} onClick={() => choose("securities")}>
                Import Securities
              </Button>
              <Button disabled={busy} onClick={() => choose("deposits")}>
                Import Deposits
              </Button>
              {__API_MOCK__ ? (
                <Button variant="outline" disabled={busy || securities.isPending} onClick={() => void loadSample()}>
                  <FlaskConical /> Sample CSV
                </Button>
              ) : null}
            </div>
            <p className="max-w-md text-xs text-muted-foreground">
              Columns: reference_id (optional), borrower_name, borrower_group, depositor_name, depositor_group, amount,
              giving_date, due_date. A row that names a security or a deposit replaces it, and replacements wait
              together for the owner. A row with no id is new.
            </p>
          </div>
        </>
      ) : (
        <>
          <div className="flex flex-wrap items-center gap-2">
            <h2 className="text-base font-semibold">
              Preview of {name} for {TARGET_NAME[created.target]}
            </h2>
            <span className="text-sm text-muted-foreground">
              {preview.total_new} new · {preview.total_replace} replace · {preview.total_invalid} skipped
            </span>
            <div className="ml-auto flex gap-2">
              <Button variant="outline" disabled={busy} onClick={() => void cancel()}>
                Cancel
              </Button>
              <Button disabled={busy || applying === 0} onClick={() => void commit()}>
                Commit {applying} {applying === 1 ? "row" : "rows"}
              </Button>
            </div>
          </div>
          <div className="min-h-0 flex-1 space-y-4 overflow-auto">
            <p className="text-sm text-muted-foreground">
              Nothing is saved yet. This preview waits {Math.round(created.expires_in / 60)} minutes. The file is
              checked on the server and nothing of its text comes back, only a code, a line and a field.
            </p>
            {preview.total_replace > 0 ? (
              <p className="text-sm">
                <span className="chip status-pending">Replaces, waits for approval</span>{" "}
                {preview.replace_sample.join(", ")}
                {preview.total_replace > preview.replace_sample.length
                  ? ` and ${preview.total_replace - preview.replace_sample.length} more`
                  : ""}
              </p>
            ) : null}
            <Warnings preview={preview} />
            <ItemTable
              title={`Skipped rows (${preview.total_invalid})`}
              chip="status-overdue"
              items={preview.problems}
              empty="No row will be skipped."
              truncated={preview.problems_truncated}
            />
            <ItemTable
              title={`Notes (${preview.notes.length})`}
              chip="status-pending"
              items={preview.notes}
              empty="No notes."
            />
            <p className="text-xs text-muted-foreground">
              Columns read: {preview.columns_read.join(", ") || "none"}. Columns not recognised:{" "}
              {preview.ignored_columns}.
            </p>
          </div>
        </>
      )}
    </section>
  );
}

/** Rows the commit still imports, but that look like a mistake. Nothing shows when there are none. */
function Warnings({ preview }: { preview: ImportPreview }) {
  if (preview.total_warnings === 0) return null;
  const more = preview.total_warnings - preview.warnings.length;
  return (
    <section aria-label="Warnings" className="rounded-md border border-border p-3 text-sm">
      <h3 className="font-medium">
        <span className="chip status-pending">Check before you commit</span> {preview.total_warnings}{" "}
        {preview.total_warnings === 1 ? "warning" : "warnings"}
      </h3>
      <p className="mt-1 text-muted-foreground">
        Commit still imports these rows. If you did not mean to, press Cancel and correct the file.
      </p>
      <ul className="mt-2 max-h-48 overflow-auto">
        {preview.warnings.map((item, i) => (
          <li key={i}>
            Line {item.line}: {warningText(item)}
          </li>
        ))}
      </ul>
      {more > 0 ? <p className="mt-1 text-xs text-muted-foreground">And {more} more.</p> : null}
    </section>
  );
}

function ItemTable({
  title,
  chip,
  items,
  empty,
  truncated,
}: {
  title: string;
  chip: string;
  items: ImportItem[];
  empty: string;
  truncated?: boolean;
}) {
  return (
    <div>
      <h3 className="mb-1 text-sm font-medium">{title}</h3>
      {items.length === 0 ? (
        <p className="text-sm text-muted-foreground">{empty}</p>
      ) : (
        <div className="overflow-auto rounded-md border border-border">
          <table className="w-full text-left text-sm">
            <thead className="bg-muted text-xs text-muted-foreground">
              <tr>
                <th className="p-2 font-medium">Line</th>
                <th className="p-2 font-medium">Field</th>
                <th className="p-2 font-medium">Code</th>
                <th className="p-2 font-medium">What it means</th>
              </tr>
            </thead>
            <tbody>
              {items.map((item, i) => (
                <tr key={i} className="border-t border-border">
                  <td className="p-2">{item.line ?? ""}</td>
                  <td className="p-2">{item.field ?? ""}</td>
                  <td className="p-2">
                    <span className={cn("chip whitespace-nowrap", chip)}>{item.code}</span>
                  </td>
                  <td className="p-2 text-muted-foreground">{messageText(item.code)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {truncated ? (
        <p className="mt-1 text-xs text-muted-foreground">Only the first 200 are listed; the counts are exact.</p>
      ) : null}
    </div>
  );
}
