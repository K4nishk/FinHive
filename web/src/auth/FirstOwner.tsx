import { useState, type FormEvent } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { signIn } from "./session";
import { createOwner } from "./setup";

const MIN_PASSWORD_LENGTH = 12; // the server's own limit, checked here to say it before sending

/** The words of this screen, in one place so they are easy to change. */
const WORDS = {
  title: "Create the owner's account",
  intro: "This happens in the browser. No commands to run.",
  email: "Email",
  password: `Password, at least ${MIN_PASSWORD_LENGTH} characters`,
  again: "The same password again",
  go: "Continue",
  short: `Use at least ${MIN_PASSWORD_LENGTH} characters.`,
  differ: "The two passwords are not the same.",
  badEmail: "Type an email address.",
  failed: "The account was not made. Try again.",
  exists: "An account already exists. Sign in.",
};

/**
 * The first start (Q208): no account exists, so the owner makes theirs and is signed in. The
 * password is asked twice because this works once only, and no one else can reset it.
 */
export function FirstOwner({ onExists }: { onExists: (notice: string) => void }) {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [again, setAgain] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (busy) return;
    const address = email.trim();
    if (!/^[^@\s]+@[^@\s]+$/.test(address)) return setError(WORDS.badEmail);
    if (password.length < MIN_PASSWORD_LENGTH) return setError(WORDS.short);
    if (password !== again) return setError(WORDS.differ);
    setBusy(true);
    setError(null);
    const made = await createOwner(address, password);
    if (made === "exists") return onExists(WORDS.exists);
    if (made === "failed") {
      setBusy(false);
      return setError(WORDS.failed);
    }
    const signedIn = await signIn(address, password);
    // Signed in: the gate shows the app. If not, the account is there, so the sign-in form is next.
    if (!signedIn.ok) onExists(signedIn.message);
  }

  return (
    <main className="flex h-full items-center justify-center p-4">
      <form
        noValidate
        onSubmit={(event) => void submit(event)}
        className="grid w-full max-w-sm gap-4 rounded-lg border border-border p-6"
      >
        <div>
          <h1 className="text-lg font-semibold tracking-tight">{WORDS.title}</h1>
          <p className="text-sm text-muted-foreground">{WORDS.intro}</p>
        </div>
        <label className="grid gap-1 text-sm">
          <span className="text-muted-foreground">{WORDS.email}</span>
          <Input
            type="email"
            name="email"
            autoComplete="username"
            required
            autoFocus
            value={email}
            onChange={(e) => setEmail(e.target.value)}
          />
        </label>
        <label className="grid gap-1 text-sm">
          <span className="text-muted-foreground">{WORDS.password}</span>
          <Input
            type="password"
            name="new-password"
            autoComplete="new-password"
            required
            value={password}
            onChange={(e) => setPassword(e.target.value)}
          />
        </label>
        <label className="grid gap-1 text-sm">
          <span className="text-muted-foreground">{WORDS.again}</span>
          <Input
            type="password"
            name="new-password-again"
            autoComplete="new-password"
            required
            value={again}
            onChange={(e) => setAgain(e.target.value)}
          />
        </label>
        {error ? (
          <p role="alert" className="text-sm text-destructive">
            {error}
          </p>
        ) : null}
        <Button type="submit" disabled={busy || email.trim() === "" || password === "" || again === ""}>
          {busy ? "Creating..." : WORDS.go}
        </Button>
      </form>
    </main>
  );
}
