import { useEffect, useState } from "react";
import { FirstOwner } from "./FirstOwner";
import { SignIn } from "./SignIn";
import { isSetupNeeded } from "./setup";

/** No session: the sign-in form, or on the very first start the owner's set-up (Q208). */
export function SignedOut({ notice }: { notice: string | null }) {
  const [setup, setSetup] = useState<boolean | null>(null);
  const [after, setAfter] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    void isSetupNeeded().then((needed) => live && setSetup(needed));
    return () => {
      live = false;
    };
  }, []);
  if (setup === null) return <p className="p-6 text-sm text-muted-foreground">Loading...</p>;
  if (setup) {
    return (
      <FirstOwner
        onExists={(message) => {
          setAfter(message);
          setSetup(false);
        }}
      />
    );
  }
  return <SignIn notice={after ?? notice} />;
}
