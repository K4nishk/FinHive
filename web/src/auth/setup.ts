// The first start (Q208): no account exists yet, and the owner makes theirs here. The server offers
// this only on the local service, to this PC, while there is no account at all.
import { SESSION_HEADER } from "./session";

/** False when it cannot be asked: the sign-in form is then shown, which says what is wrong. */
export async function isSetupNeeded(): Promise<boolean> {
  try {
    const response = await fetch("/api/auth/setup", { headers: { Accept: "application/json" }, cache: "no-store" });
    if (!response.ok) return false;
    return ((await response.json()) as { needed?: boolean }).needed === true;
  } catch {
    return false;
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
