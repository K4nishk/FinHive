import { App } from "./App";
import { ReportPrintPage } from "@/features/reports/ReportPrintPage";
import { printIdOf, usePath } from "@/lib/route";

/**
 * The shell, and over it the print view when the path is `/reports/<id>/print`. The shell stays
 * mounted (hidden) so its open tabs and drafts are still there when the person comes back.
 */
export function Root() {
  const printId = printIdOf(usePath());
  return (
    <>
      <div className="h-full" hidden={printId !== null}>
        <App />
      </div>
      {printId ? <ReportPrintPage reportId={printId} /> : null}
    </>
  );
}
