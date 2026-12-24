import { useEffect, useState } from "react";
import { readSetup } from "./setup";

/** The online demo only: one line in the app and on the sign-in page. The server says if it is one. */
export function DemoNote() {
  const [demo, setDemo] = useState(false);
  useEffect(() => {
    let live = true;
    void readSetup().then((found) => live && setDemo(found.demo && !found.noSignIn));
    return () => {
      live = false;
    };
  }, []);
  return demo ? <DemoLine /> : null;
}

export function DemoLine() {
  return (
    <p className="shrink-0 border-b border-border bg-muted px-4 py-1.5 text-xs text-muted-foreground print:hidden">
      Demo with made-up data. Do not type real names, PANs or amounts.
    </p>
  );
}
