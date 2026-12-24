// A report on the deposits chosen on the Deposits tab, worked out and sent without leaving that tab.
import { Dialog } from "@/components/ui/dialog";
import { securityIdsText } from "@/features/securities/ActionDialogs";
import { countOf, type PickedRows } from "@/features/securities/ledger";
import { ReportCalculator } from "./ReportCalculator";

export function DepositReportDialog(props: { picked: PickedRows; onClose: () => void; onSent: () => void }) {
  const { ids } = props.picked;
  return (
    <Dialog
      open
      onOpenChange={(open) => (open ? undefined : props.onClose())}
      title={`Report on ${countOf(ids.length, "deposits")}`}
      description={securityIdsText(
        ids.map((reference_id) => ({ reference_id })),
        5,
        "deposits",
      )}
      className="max-h-[90dvh] max-w-6xl grid-cols-[minmax(0,1fr)] overflow-y-auto"
    >
      <ReportCalculator picked={props.picked} fixed onSent={props.onSent} onCancel={props.onClose} />
    </Dialog>
  );
}
