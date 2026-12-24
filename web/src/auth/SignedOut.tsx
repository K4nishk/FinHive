import { useEffect, useState } from "react";
import { DemoLine } from "./DemoNote";
import { FirstOwner } from "./FirstOwner";
import { NoSignIn } from "./NoSignIn";
import { SignIn } from "./SignIn";
import { readSetup, type Setup } from "./setup";

/** No session: the sign-in form, the owner's set-up on the very first start (Q208), or the way back in. */
export function SignedOut({ notice }: { notice: string | null }) {
  const [setup, setSetup] = useState<Setup | null>(null);
  const [after, setAfter] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    void readSetup().then((found) => live && setSetup(found));
    return () => {
      live = false;
    };
  }, []);
  if (setup === null) return <p className="p-6 text-sm text-muted-foreground">Loading...</p>;
  if (setup.needed) {
    return (
      <FirstOwner
        onExists={(message) => {
          setAfter(message);
          setSetup({ needed: false, noSignIn: false, demo: false });
        }}
      />
    );
  }
  if (setup.noSignIn) return <NoSignIn demo={setup.demo} onCheck={() => void readSetup().then(setSetup)} />;
  return (
    <div className="flex h-full flex-col">
      {setup.demo ? <DemoLine /> : null}
      <div className="min-h-0 flex-1">
        <SignIn notice={after ?? notice} />
      </div>
    </div>
  );
}
