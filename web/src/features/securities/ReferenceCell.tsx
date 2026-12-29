// The reference id, and under it the mark of a row that has a twin in the other list (Q209). In the
// same cell, so it takes no width from the dates and the status.
import type { CustomCellRendererProps } from "ag-grid-react";
import type { Security } from "@/api/types";

export interface ReferenceCellParams {
  twins: ReadonlySet<string>;
  twinLabel: string;
}

export function ReferenceCell({
  data,
  value,
  twins,
  twinLabel,
}: CustomCellRendererProps<Security, string> & ReferenceCellParams) {
  const marked = data !== undefined && twins.has(data.reference_id);
  return (
    <div className="flex h-full flex-col items-start justify-center gap-0.5 leading-tight">
      <span>{value}</span>
      {marked ? <span className="chip status-pending text-[11px] leading-4">{twinLabel}</span> : null}
    </div>
  );
}
