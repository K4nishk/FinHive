// Step-up (Q182): before the owner's key backup or a team reset, the owner types their own password.
// The typed value lives in this dialog's state only; the parent unmounts the dialog when it closes, so
// the value goes with it, and nothing is written to storage or a URL.
import { useState, type FormEvent } from "react";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";

export function PasswordCheckDialog(props: {
  title: string;
  description: string;
  confirmLabel: string;
  destructive?: boolean;
  onCancel: () => void;
  onConfirm: (password: string) => void;
}) {
  const [password, setPassword] = useState("");

  function submit(event: FormEvent) {
    event.preventDefault();
    const typed = password;
    setPassword("");
    props.onConfirm(typed);
  }

  return (
    <Dialog
      open
      onOpenChange={(open) => (open ? undefined : props.onCancel())}
      title={props.title}
      description={props.description}
      className="[overflow-wrap:anywhere]"
    >
      <form className="flex flex-col gap-3" onSubmit={submit}>
        <label className="flex flex-col gap-1 text-sm">
          Your password
          <Input
            type="password"
            autoComplete="current-password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            required
            autoFocus
          />
        </label>
        <div className="flex justify-end gap-2">
          <Button type="button" variant="outline" onClick={props.onCancel}>
            Cancel
          </Button>
          <Button
            type="submit"
            variant={props.destructive ? "destructive" : "default"}
            disabled={password.length === 0}
          >
            {props.confirmLabel}
          </Button>
        </div>
      </form>
    </Dialog>
  );
}
