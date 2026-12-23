// The first start (Q208): no account exists yet, and the owner makes theirs here. The server offers
// this only on the local service, to this PC, while there is no account at all.
import { SESSION_HEADER } from "./session";

/**
 * `needed`: the owner's account can be made here. `noSignIn`: it cannot, and no one can sign in
 * either, so the account command is the way in (`demo`: on the demo ledger). Neither: sign in.
 */
export type Setup = { needed: boolean; noSignIn: boolean; demo: boolean };

/** When it cannot be asked, the sign-in form is shown, which says what is wrong. */
export async function readSetup(): Promise<Setup> {
  const signIn = { needed: false, noSignIn: false, demo: false };
  try {
    const response = await fetch("/api/auth/setup", { headers: { Accept: "application/json" }, cache: "no-store" });
    if (!response.ok) return signIn;
    const body = (await response.json()) as { needed?: boolean; no_sign_in?: boolean; demo?: boolean };
    return { needed: body.needed === true, noSignIn: body.no_sign_in === true, demo: body.demo === true };
  } catch {
    return signIn;
  }
}

/** "exists": someone made an account first, so this person signs in. */
export type CreateOwnerResult = "created" | "exists" | "failed";

export async function createOwner(email: string, password: string): Promise<CreateOwnerResult> {
  try {
    const response = await fetch("/api/auth/setup", {
      method: "POST",
      headers: {
        Accept: "application/json, application/problem+json",
        "Content-Type": "application/json",
        [SESSION_HEADER]: "cookie",
      },
      body: JSON.stringify({ email, password }),
      cache: "no-store",
    });
    if (response.ok) return "created";
    return response.status === 409 ? "exists" : "failed";
  } catch {
    return "failed";
  }
}
