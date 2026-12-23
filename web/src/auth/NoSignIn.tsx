import { Button } from "@/components/ui/button";

const COMMAND = "-m loan_manager.infrastructure.auth.seed";

/** The words of this screen, in one place so they are easy to change. */
const WORDS = {
  title: "No account can open this ledger",
  intro:
    "The accounts on this computer and this ledger do not belong together, so the owner's account " +
    "cannot be made here. The account command puts this right.",
  close: "Close FinHive: close its window, or press Ctrl+C in the Terminal.",
  run: "In the folder that holds run_windows.bat and run_mac.sh, run the account command.",
  again: "Start FinHive again and sign in.",
  keeps: "If owner@finhive.local already exists, it keeps its old password. The command does not ask for a new one.",
  demo: "This is the demo ledger. Before the command, run this line in the same window, and close the window afterwards.",
  check: "Check again",
};

function Line({ system, children }: { system: string; children: string }) {
  return (
    <div className="grid gap-1">
      <span className="text-muted-foreground">{system}</span>
      <code className="block overflow-x-auto whitespace-pre rounded-md border border-border p-2 text-xs">
        {children}
      </code>
    </div>
  );
}

/**
 * No one can sign in and the owner's account cannot be made in the browser: accounts with no
 * member of this ledger, or members with no account. Only someone with the files can put it right.
 */
export function NoSignIn({ demo, onCheck }: { demo: boolean; onCheck: () => void }) {
  return (
    <main className="flex h-full items-center justify-center overflow-y-auto p-4">
      <section className="grid w-full max-w-lg gap-4 rounded-lg border border-border p-6 text-sm">
        <div>
          <h1 className="text-lg font-semibold tracking-tight">{WORDS.title}</h1>
          <p className="text-muted-foreground">{WORDS.intro}</p>
        </div>
        <ol className="grid list-decimal gap-3 pl-5">
          <li>{WORDS.close}</li>
          <li className="grid gap-2">
            {WORDS.run}
            {demo ? (
              <>
                <p>{WORDS.demo}</p>
                <Line system="Windows (PowerShell)">
                  {'$env:FINHIVE_DB_PATH = "$env:USERPROFILE\\finhive-demo\\demo.db"'}
                </Line>
                <Line system="Mac">{'export FINHIVE_DB_PATH="$HOME/finhive-demo/demo.db"'}</Line>
              </>
            ) : null}
            <Line system="Windows">{`.\\.venv\\Scripts\\python.exe ${COMMAND}`}</Line>
            <Line system="Mac">{`.venv/bin/python ${COMMAND}`}</Line>
          </li>
          <li>{WORDS.again}</li>
        </ol>
        <p>{WORDS.keeps}</p>
        <Button type="button" variant="outline" onClick={onCheck}>
          {WORDS.check}
        </Button>
      </section>
    </main>
  );
}
