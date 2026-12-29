// One file for both modal kinds: Dialog (forms) and AlertDialog (confirm a destructive action).
import * as AlertDialogPrimitive from "@radix-ui/react-alert-dialog";
import * as DialogPrimitive from "@radix-ui/react-dialog";
import type { ReactNode } from "react";
import { cn } from "@/lib/utils";

const overlay = "fixed inset-0 z-50 bg-black/40";
const panel =
  "fixed left-1/2 top-1/2 z-50 grid w-full max-w-md -translate-x-1/2 -translate-y-1/2 gap-4 " +
  "rounded-md border border-border bg-background p-6 shadow-lg";

export function Dialog(props: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: string;
  description?: string;
  children: ReactNode;
  className?: string;
}) {
  return (
    <DialogPrimitive.Root open={props.open} onOpenChange={props.onOpenChange}>
      <DialogPrimitive.Portal>
        <DialogPrimitive.Overlay className={overlay} />
        <DialogPrimitive.Content
          className={cn(panel, props.className)}
          onEscapeKeyDown={(e) => {
            // Escape in a box with its suggestions open closes the suggestions, not the window.
            if ((e.target as Element | null)?.matches?.('[role="combobox"][aria-expanded="true"]')) e.preventDefault();
          }}
        >
          <DialogPrimitive.Title className="text-base font-semibold">{props.title}</DialogPrimitive.Title>
          {props.description ? (
            <DialogPrimitive.Description className="text-sm text-muted-foreground">
              {props.description}
            </DialogPrimitive.Description>
          ) : null}
          {props.children}
        </DialogPrimitive.Content>
      </DialogPrimitive.Portal>
    </DialogPrimitive.Root>
  );
}

export function ConfirmDialog(props: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: string;
  description: string;
  confirmLabel: string;
  destructive?: boolean;
  onConfirm: () => void;
}) {
  return (
    <AlertDialogPrimitive.Root open={props.open} onOpenChange={props.onOpenChange}>
      <AlertDialogPrimitive.Portal>
        <AlertDialogPrimitive.Overlay className={overlay} />
        <AlertDialogPrimitive.Content className={panel}>
          <AlertDialogPrimitive.Title className="text-base font-semibold">{props.title}</AlertDialogPrimitive.Title>
          <AlertDialogPrimitive.Description className="text-sm text-muted-foreground">
            {props.description}
          </AlertDialogPrimitive.Description>
          <div className="flex justify-end gap-2">
            <AlertDialogPrimitive.Cancel className="h-9 rounded-md border border-border px-4 text-sm hover:bg-muted">
              Cancel
            </AlertDialogPrimitive.Cancel>
            <AlertDialogPrimitive.Action
              onClick={props.onConfirm}
              className={cn(
                "h-9 rounded-md px-4 text-sm font-medium",
                props.destructive ? "bg-destructive text-destructive-foreground" : "bg-accent text-accent-foreground",
              )}
            >
              {props.confirmLabel}
            </AlertDialogPrimitive.Action>
          </div>
        </AlertDialogPrimitive.Content>
      </AlertDialogPrimitive.Portal>
    </AlertDialogPrimitive.Root>
  );
}
