// Export (Q35: the server writes the file). The artifact frame blocks downloads, so the CSV is
// shown here with the formula guard already applied (CWE-1236), with a Copy button. A real
// download appears only where the page is not framed.
import { useQuery } from "@tanstack/react-query";
import { Copy, Download } from "lucide-react";
import { useRef } from "react";
import { toast } from "sonner";
import { fetchSecuritiesExport } from "@/api/securities";
import { SECURITIES, type Ledger } from "@/features/securities/ledger";
import { Button } from "@/components/ui/button";
import { canDownload, countGuardedInCsv } from "@/lib/csv";

export function ExportTab({ ledger = SECURITIES }: { ledger?: Ledger }) {
  const area = useRef<HTMLTextAreaElement>(null);
  const exported = useQuery({
    queryKey: ["export", ledger.list],
    queryFn: () => fetchSecuritiesExport(ledger.base),
    gcTime: 0,
  });
  const csv = exported.data;

  async function copy() {
    if (!csv) return;
    try {
      await navigator.clipboard.writeText(csv);
      toast.success("CSV copied.");
    } catch {
      // The frame may refuse the clipboard. Select the text so the person can copy it themselves.
      area.current?.focus();
      area.current?.select();
      toast.error("The clipboard was refused. The text is selected: press Ctrl+C or Cmd+C.");
    }
  }

  function download() {
    if (!csv) return;
    const url = URL.createObjectURL(new Blob([csv], { type: "text/csv" }));
    const link = document.createElement("a");
    link.href = url;
    link.download = `${ledger.nouns}.csv`;
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 0); // after the click has started the download
  }

  return (
    <section className="flex h-full min-h-0 flex-col gap-3 p-4">
      <div className="flex flex-wrap items-center gap-2">
        <Button disabled={!csv} onClick={() => void copy()}>
          <Copy /> Copy CSV
        </Button>
        {canDownload() ? (
          <Button variant="outline" disabled={!csv} onClick={download}>
            <Download /> Download {ledger.nouns}.csv
          </Button>
        ) : (
          <span className="text-sm text-muted-foreground">This page cannot save a file here, so use Copy CSV.</span>
        )}
        <span className="ml-auto text-sm text-muted-foreground" aria-live="polite">
          {exported.isPending
            ? "Preparing the export…"
            : csv
              ? `${countGuardedInCsv(csv)} cells carry the formula guard (a leading ')`
              : ""}
        </span>
      </div>
      {exported.isError ? (
        <p className="text-sm text-destructive">
          The export could not be made. Nothing is shown rather than a partial file.
        </p>
      ) : (
        <textarea
          ref={area}
          readOnly
          aria-label="Exported CSV"
          value={csv ?? ""}
          spellCheck={false}
          wrap="off"
          className="min-h-0 flex-1 resize-none rounded-md border border-border bg-background p-3 font-mono text-xs focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        />
      )}
      <p className="text-xs text-muted-foreground">
        A cell that starts with = + - @ a tab or a carriage return gets a leading &apos; so a spreadsheet reads it as
        text, not a formula.
      </p>
    </section>
  );
}
