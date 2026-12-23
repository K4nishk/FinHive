import type { CustomCellRendererProps } from "ag-grid-react";
import { CalendarPlus, CheckCheck, Copy, MoreHorizontal, Trash2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import type { Loan } from "@/api/types";

/** What the grid passes every cell renderer through its `context`. */
export interface LoanGridContext {
  canWrite: boolean;
  /** Reference ids named by a pending report. */
  awaitingApproval: ReadonlySet<string>;
  onDuplicate: (loan: Loan) => void;
  onDelete: (loan: Loan) => void;
  onExtend: (loan: Loan) => void;
  /** Absent on a list that has no paid off (Deposits). */
  onPaidOff?: (loan: Loan) => void;
  /** "loan" or "deposit", for the menu's accessible name. */
  noun: string;
}

/** The "⋯" row menu (decision Q29: AG Grid Community has no right-click context menu). */
export function RowActions({ data, context }: CustomCellRendererProps<Loan, unknown, LoanGridContext>) {
  if (!data || !context.canWrite) return null;
  const awaiting = context.awaitingApproval.has(data.reference_id);
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button variant="ghost" size="icon" aria-label={`Actions for ${context.noun} ${data.reference_id}`}>
          <MoreHorizontal />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end">
        <DropdownMenuItem onSelect={() => context.onDuplicate(data)}>
          <Copy /> Duplicate
        </DropdownMenuItem>
        <DropdownMenuItem onSelect={() => context.onExtend(data)}>
          <CalendarPlus /> Extend
        </DropdownMenuItem>
        {context.onPaidOff ? (
          <DropdownMenuItem onSelect={() => context.onPaidOff!(data)}>
            <CheckCheck /> Mark paid off
          </DropdownMenuItem>
        ) : null}
        <DropdownMenuSeparator />
        <DropdownMenuItem disabled={awaiting} className="text-destructive" onSelect={() => context.onDelete(data)}>
          <Trash2 /> {awaiting ? "Awaiting approval" : "Delete"}
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
