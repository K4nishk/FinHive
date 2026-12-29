// Add a member (Q226, owner only): their email, their role and the owner's own password (step-up, as for a
// reset). The values live in this dialog's state only; the parent unmounts it when it closes.
import { useState, type FormEvent } from "react";
import type { NewMemberRole } from "@/api/accountSettings";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";

const ROLES = [
  ["viewer", "viewer"],
  ["bookkeeper", "bookkeeper"],
] as const;

export function AddMemberDialog(props: {
  onCancel: () => void;
  onAdd: (email: string, role: NewMemberRole, password: string) => void;
}) {
  const [email, setEmail] = useState("");
  const [role, setRole] = useState<NewMemberRole>("viewer");
  const [password, setPassword] = useState("");

  function submit(event: FormEvent) {
    event.preventDefault();
    const typed = password;
    setPassword("");
    props.onAdd(email.trim(), role, typed);
  }

  return (
    <Dialog
      open
      onOpenChange={(open) => (open ? undefined : props.onCancel())}
      title="Add a member"
      description="FinHive makes a temporary password and shows it once. They must change it when they first sign in."
    >
      <form className="flex flex-col gap-3" onSubmit={submit}>
        <label className="flex flex-col gap-1 text-sm">
          Their email
          <Input type="email" autoComplete="off" value={email} onChange={(e) => setEmail(e.target.value)} required />
        </label>
        <label className="flex flex-col gap-1 text-sm">
          Their role
          <Select label="Their role" value={role} onChange={setRole} options={ROLES} />
        </label>
        <label className="flex flex-col gap-1 text-sm">
          Your password
          <Input
            type="password"
            autoComplete="current-password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            required
          />
        </label>
        <div className="flex justify-end gap-2">
          <Button type="button" variant="outline" onClick={props.onCancel}>
            Cancel
          </Button>
          <Button type="submit" disabled={email.trim() === "" || password.length === 0}>
            Add member
          </Button>
        </div>
      </form>
    </Dialog>
  );
}
