// A secret shown once (Q137, Q142): a new password or the key backup's passphrase. It shows as ***
// until "Reveal"; "Copy" puts it on the clipboard. The value lives only in the parent's state while
// this dialog is open: closing it drops the value, and nothing is written to storage or a URL.
import { Copy, Eye, EyeOff } from "lucide-react";
import { useState, type ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { MASK } from "./accountText";

export function ShowOnceDialog(props: {
  title: string;
  description: string;
  secret: string;
  /** The text a screen reader names the secret by ("New password", "Passphrase"). */
  label: string;
  onClose: () => void;
  /** Below the secret: a "saved it" check or a note. Default: a Close button. */
  children?: ReactNode;
}) {
  const [shown, setShown] = useState(false);
  const [copied, setCopied] = useState<"yes" | "no" | null>(null);

  async function copy() {
    try {
      await navigator.clipboard.writeText(props.secret);
      setCopied("yes");
    } catch {
      setCopied("no");
    }
  }

  return (
    <Dialog
      open
      onOpenChange={(open) => (open ? undefined : props.onClose())}
      title={props.title}
      description={props.description}
      className="[overflow-wrap:anywhere]"
    >
      <div className="flex flex-col gap-3">
        <div className="flex items-center gap-2">
          <output
            aria-label={props.label}
            className="min-h-9 flex-1 break-all rounded-md border border-border bg-muted px-3 py-2 font-mono text-sm"
          >
            {shown ? props.secret : MASK}
          </output>
          <Button
            variant="outline"
            size="icon"
            onClick={() => setShown((s) => !s)}
            aria-label={shown ? "Hide" : "Reveal"}
            aria-pressed={shown}
          >
            {shown ? <EyeOff /> : <Eye />}
          </Button>
          <Button variant="outline" size="icon" onClick={() => void copy()} aria-label="Copy">
            <Copy />
          </Button>
        </div>
        <p className="min-h-5 text-xs text-muted-foreground" aria-live="polite">
          {copied === "yes" ? "Copied. Paste it into your password manager now." : null}
          {copied === "no" ? "Copy did not work here. Reveal it and write it down." : null}
        </p>
        <p className="text-sm text-muted-foreground">FinHive shows this once. It cannot show it again.</p>
        {props.children ?? (
          <div className="flex justify-end">
            <Button onClick={props.onClose}>Close</Button>
          </div>
        )}
      </div>
    </Dialog>
  );
}
