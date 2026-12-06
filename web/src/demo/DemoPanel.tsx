// The guided demo as a panel docked at the side (a bottom sheet on a phone). It never covers the
// app with a modal: the screen it acts on stays in view. Back and Next, and the left and right
// arrow keys, move between steps; "Show me" performs the step in the app; "Reset demo" reseeds the
// made-up data so the run can start again.
import { ChevronLeft, ChevronRight, Loader2, Play, RotateCcw, X } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { DEMO_STEPS, type DemoContext } from "./steps";

/** True when an arrow key belongs to something else: a field, the grid, or an open dialog. */
function arrowsBelongElsewhere(event: KeyboardEvent): boolean {
  if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return true;
  const target = event.target instanceof Element ? event.target : null;
  if (target?.closest("input, textarea, select, [contenteditable='true'], .ag-root-wrapper")) return true;
  return document.querySelector("[role='dialog'], [role='alertdialog']") !== null;
}

export function DemoPanel(props: { ctx: DemoContext; onReset: () => void; onClose: () => void }) {
  const [index, setIndex] = useState(0);
  const [running, setRunning] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [minimised, setMinimised] = useState(false);
  const runId = useRef(0);
  const step = DEMO_STEPS[index]!;

  const go = useCallback((to: number) => {
    setIndex(Math.min(Math.max(to, 0), DEMO_STEPS.length - 1));
    setProblem(null);
  }, []);

  useEffect(() => {
    function onKey(event: KeyboardEvent) {
      if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
      if (arrowsBelongElsewhere(event)) return;
      event.preventDefault();
      setIndex((i) => Math.min(Math.max(i + (event.key === "ArrowRight" ? 1 : -1), 0), DEMO_STEPS.length - 1));
      setProblem(null);
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  async function perform(label: string, run: (ctx: DemoContext) => Promise<void>) {
    const mine = ++runId.current;
    setRunning(label);
    setProblem(null);
    try {
      await run(props.ctx);
    } catch (error) {
      if (mine === runId.current) setProblem(error instanceof Error ? error.message : "That step did not finish.");
    } finally {
      if (mine === runId.current) setRunning(null);
    }
  }

  function reset() {
    runId.current += 1; // a run still in flight no longer reports
    setRunning(null);
    setProblem(null);
    setIndex(0);
    props.onReset();
  }

  return (
    <aside
      aria-label="Guided demo"
      className={cn(
        "fixed inset-x-0 bottom-0 z-[45] flex flex-col border-t border-border bg-background shadow-lg",
        "md:static md:z-auto md:w-80 md:shrink-0 md:border-l md:border-t-0 md:shadow-none",
        minimised ? "" : "max-h-[55vh] md:max-h-none",
      )}
    >
      <header className="flex h-12 shrink-0 items-center justify-between gap-2 border-b border-border px-4">
        <h2 className="text-sm font-semibold">Guided demo</h2>
        <span className="ml-auto text-xs text-muted-foreground" aria-live="polite">
          Step {index + 1} of {DEMO_STEPS.length}
        </span>
        <Button
          variant="ghost"
          size="icon"
          className="md:hidden"
          onClick={() => setMinimised((m) => !m)}
          aria-label={minimised ? "Show the demo steps" : "Hide the demo steps"}
        >
          <ChevronRight className={cn("size-4 transition-transform", minimised ? "-rotate-90" : "rotate-90")} />
        </Button>
        <Button variant="ghost" size="icon" onClick={props.onClose} aria-label="Close the demo">
          <X />
        </Button>
      </header>

      <div className={cn("flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto p-4", minimised && "hidden md:flex")}>
        <ol className="flex gap-1" aria-label="Steps">
          {DEMO_STEPS.map((s, i) => (
            <li key={s.id} className="flex-1">
              <button
                onClick={() => go(i)}
                aria-label={`Go to step ${i + 1}: ${s.title}`}
                aria-current={i === index ? "step" : undefined}
                className={cn(
                  "h-1.5 w-full rounded-full",
                  i === index ? "bg-accent" : i < index ? "bg-foreground/40" : "bg-border",
                )}
              />
            </li>
          ))}
        </ol>
        <h3 className="text-base font-semibold">{step.title}</h3>
        <p className="text-sm">{step.text}</p>
        <div className="flex flex-wrap gap-2">
          {step.actions.map((action, i) => (
            <Button
              key={action.label}
              variant={i === 0 ? "default" : "outline"}
              disabled={running !== null}
              onClick={() => void perform(action.label, action.run)}
            >
              {running === action.label ? <Loader2 className="animate-spin" /> : <Play />} {action.label}
            </Button>
          ))}
        </div>
        {problem ? (
          <p role="alert" className="text-sm text-destructive">
            {problem}
          </p>
        ) : null}
      </div>

      <footer
        className={cn("flex shrink-0 items-center gap-2 border-t border-border p-3", minimised && "hidden md:flex")}
      >
        <Button variant="outline" size="sm" disabled={index === 0} onClick={() => go(index - 1)}>
          <ChevronLeft /> Back
        </Button>
        <Button variant="outline" size="sm" disabled={index === DEMO_STEPS.length - 1} onClick={() => go(index + 1)}>
          Next <ChevronRight />
        </Button>
        <Button
          variant="ghost"
          size="sm"
          className="ml-auto"
          onClick={reset}
          title="Reseed the made-up data and start again"
        >
          <RotateCcw /> Reset demo
        </Button>
      </footer>
    </aside>
  );
}
