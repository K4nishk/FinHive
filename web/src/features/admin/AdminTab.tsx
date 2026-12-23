// Owner admin. Recompute statuses re-reads every security's due date and fixes Active and Overdue.
// Owner only: the bookkeeper and viewer get 403, and never see this screen.
import { useQueryClient } from "@tanstack/react-query";
import { RefreshCw } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { recomputeStatuses } from "@/api/account";
import { ApiError } from "@/api/client";
import { can } from "@/auth/permissions";
import { useRole } from "@/auth/role";
import { Button } from "@/components/ui/button";
import { securitiesKey } from "@/features/securities/useSecurities";

export function AdminTab() {
  const { role } = useRole();
  const client = useQueryClient();
  const [changed, setChanged] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);

  async function run() {
    setBusy(true);
    try {
      const result = await recomputeStatuses();
      setChanged(result.changed);
      await client.invalidateQueries({ queryKey: securitiesKey });
    } catch (error) {
      toast.error(
        error instanceof ApiError && error.status === 403
          ? "Only an owner can recompute statuses (403)."
          : "Statuses were not recomputed.",
      );
    } finally {
      setBusy(false);
    }
  }

  if (!can(role, "admin.recompute"))
    return <p className="p-4 text-sm text-muted-foreground">Only an owner can use admin tools.</p>;

  return (
    <section className="flex flex-col gap-3 p-4">
      <h2 className="text-base font-semibold">Recompute statuses</h2>
      <p className="max-w-xl text-sm text-muted-foreground">
        Sets each Active or Overdue security from its due date: past due is Overdue, otherwise Active. Pending and
        Paidoff securities are left alone.
      </p>
      <div className="flex items-center gap-3">
        <Button disabled={busy} onClick={() => void run()}>
          <RefreshCw /> Recompute statuses
        </Button>
        <span className="text-sm" aria-live="polite">
          {changed === null ? "" : `${changed} securities changed`}
        </span>
      </div>
    </section>
  );
}
