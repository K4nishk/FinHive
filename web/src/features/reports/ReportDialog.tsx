// A report on the rows chosen on the Securities or the Deposits tab, worked out and sent without leaving
// that tab (Q233).
import { Dialog } from "@/components/ui/dialog";
import { securityIdsText } from "@/features/securities/ActionDialogs";
import { countOf, ledgerOf, type PickedRows } from "@/features/securities/ledger";
import { ReportCalculator } from "./ReportCalculator";

export function ReportDialog(props: { picked: PickedRows; onClose: () => void; onSent: () => void }) {
  const { ids, list } = props.picked;
  return (
    <Dialog
      open
      onOpenChange={(open) => (open ? undefined : props.onClose())}
      title={`Report on ${countOf(ids.length, list)}`}
      description={securityIdsText(
        ids.map((reference_id) => ({ reference_id })),
        5,
        ledgerOf(list).nouns,
      )}
      className="max-h-[90dvh] max-w-6xl grid-cols-[minmax(0,1fr)] overflow-y-auto"
    >
      <ReportCalculator picked={props.picked} onSent={props.onSent} onCancel={props.onClose} />
    </Dialog>
  );
}
