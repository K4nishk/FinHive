// Account settings, owner: where the master key is kept, "Change location", and who moved it.
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { getKeyPlaceStatus, type KeyPlaceStatus, type Moved } from "@/api/key";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { formatWhen } from "@/lib/utils";
import { TEXT } from "./keyText";
import { MoveKeyFlow } from "./MoveKeyFlow";
import { NewKeyOffer } from "./NewKeyOffer";

export const keyPlaceKey = ["key", "place"] as const;

const ACTIONS: Record<KeyPlaceStatus["moves"][number]["action"], string> = {
  set: "Set the key's place",
  moved: "Moved the key",
  restored: "Restored the key from a backup",
};

/** Renders nothing where there is no such route (a hosted FinHive). */
export function KeyPlaceSection() {
  const client = useQueryClient();
  const status = useQuery({ queryKey: keyPlaceKey, queryFn: getKeyPlaceStatus, retry: false });
  const [changing, setChanging] = useState(false);
  const [done, setDone] = useState<Moved | null>(null);
  const s = status.data;
  if (!s) return null;

  function moved(answer: Moved) {
    setChanging(false);
    setDone(answer);
    void client.invalidateQueries({ queryKey: keyPlaceKey });
    void client.invalidateQueries({ queryKey: ["account", "key"] });
  }

  return (
    <div className="flex max-w-xl flex-col gap-3">
      <h2 className="text-base font-semibold">{TEXT.keptTitle}</h2>
      <p className="break-all text-sm font-medium" data-testid="key-place">
        {s.saved_place ?? TEXT.keptNowhere}
      </p>
      {s.saved_place ? <p className="text-sm text-muted-foreground">{TEXT.keptNote}</p> : null}
      {s.keeps_access_rules === false ? <p className="text-sm text-destructive">{TEXT.noAccessRules}</p> : null}
      {s.new_key_advised ? <p className="text-sm text-destructive">{TEXT.newKeyAdvised}</p> : null}
      {s.old_copy_left ? <p className="text-sm text-destructive">{TEXT.oldCopyLeft}</p> : null}
      {done ? (
        <p role="status" className="text-sm">
          {TEXT.moved}
        </p>
      ) : null}
      {done?.offer_rotation ? (
        <div className="flex flex-col gap-3 rounded-md border border-border p-3">
          <h3 className="text-sm font-semibold">{TEXT.newKeyTitle}</h3>
          <NewKeyOffer onClose={() => setDone({ ...done, offer_rotation: false })} />
        </div>
      ) : null}
      {s.movable ? (
        <div>
          <Button
            variant="outline"
            onClick={() => {
              setDone(null);
              setChanging(true);
            }}
          >
            {TEXT.change}
          </Button>
        </div>
      ) : null}
      {s.moves.length > 0 ? (
        <>
          <h3 className="text-sm font-semibold">{TEXT.activity}</h3>
          <ul className="grid gap-1 text-sm" aria-label={TEXT.activity}>
            {s.moves.map((m) => (
              <li key={`${m.at}-${m.action}`}>
                {formatWhen(m.at)}: {ACTIONS[m.action]}
                {m.user_number === null ? " (nobody signed in)" : ` (user ${m.user_number})`}
              </li>
            ))}
          </ul>
        </>
      ) : null}
      <Dialog
        open={changing}
        onOpenChange={setChanging}
        title={TEXT.changeTitle}
        description={TEXT.chooseLead}
        className="max-h-[90vh] max-w-lg overflow-y-auto"
      >
        {changing ? <MoveKeyFlow onMoved={moved} /> : null}
      </Dialog>
    </div>
  );
}
