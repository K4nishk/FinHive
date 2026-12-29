// The words Account settings shows (lane W-ACCT). Pure functions, so the tests pin the wording.
import { ApiError } from "@/api/client";
import type { KeyStatus } from "@/api/accountSettings";
import { formatDate } from "@/lib/utils";

/** What a secret shows as until "Reveal" is pressed. */
export const MASK = "***";

/** Q151: the banner for a key set in the environment. */
export const ENVIRONMENT_BANNER = "Your key is set in .env";

/** Q141, Q142, Q148: every key banner links to the plain-words page in the repository. */
export const ROTATION_GUIDE_URL = "https://github.com/K4nishk/FinHive/blob/development/docs/security/key-rotation.md";

/** Q230: how to add members and reset passwords with, and without, the Supabase secret key. */
export const SUPABASE_GUIDE_URL =
  "https://github.com/K4nishk/FinHive/blob/development/docs/security/supabase-accounts.md";

export interface Banner {
  tone: "warning" | "info";
  text: string;
  /** Show the "How key rotation works" link to ROTATION_GUIDE_URL. */
  guide?: boolean;
}

/** Q149: after a rotation, until the next key backup download. */
export function backupBanner(status: Pick<KeyStatus, "backup_due"> | null | undefined): Banner | null {
  if (!status?.backup_due) return null;
  return {
    tone: "warning",
    text: "The encryption key was rotated. Download a new key backup under Account settings: the old one cannot open the new key.",
    guide: true,
  };
}

/** "1 day", "7 days". */
function days(n: number): string {
  return `${n} ${n === 1 ? "day" : "days"}`;
}

/**
 * Q199: the hosted key's countdown on Account settings, "Key rotation due in N days (date)". Null when the
 * key is not a hosted one (the desktop shows its own two lines).
 */
export function countdownText(
  status: Pick<KeyStatus, "hosted" | "due_on" | "days_left"> | null | undefined,
): string | null {
  if (!status?.hosted || !status.due_on || status.days_left == null) return null;
  const on = formatDate(status.due_on);
  if (status.days_left < 0) return `Key rotation is overdue by ${days(-status.days_left)} (${on})`;
  if (status.days_left === 0) return `Key rotation is due today (${on})`;
  return `Key rotation due in ${days(status.days_left)} (${on})`;
}

/** The encryption-key banner: 14 days before the due date, overdue, or a key from .env. For a hosted key (Q199):
 * 30, 7 and 2 days before the due date, and overdue. */
export function keyBanner(
  status: Pick<KeyStatus, "banner" | "due_on" | "days_left"> | null | undefined,
): Banner | null {
  switch (status?.banner) {
    case "due_30":
    case "due_7":
    case "due_2": {
      const left = status.days_left == null ? "" : status.days_left <= 0 ? " today" : ` in ${days(status.days_left)}`;
      return {
        tone: status.banner === "due_30" ? "info" : "warning",
        text: `The hosted encryption key is due for rotation${left} (${formatDate(status.due_on)}).`,
        guide: true,
      };
    }
    case "due_soon":
      return {
        tone: "info",
        text: `The encryption key is due for rotation on ${formatDate(status.due_on)}.`,
        guide: true,
      };
    case "overdue":
      return {
        tone: "warning",
        text:
          status.days_left == null
            ? "The encryption key is overdue for rotation. Rotate it now under Account settings."
            : `The hosted encryption key is overdue for rotation (due ${formatDate(status.due_on)}). Follow the rotation steps now.`,
        guide: true,
      };
    case "environment":
      return {
        tone: "info",
        text: `${ENVIRONMENT_BANNER}. FinHive does not rotate it: change it there by hand.`,
        guide: true,
      };
    default:
      return null;
  }
}

const MESSAGES: Record<string, string> = {
  wrong_password: "The current password is wrong.",
  rate_limited: "Too many attempts. Wait a few minutes, then try again.",
  password_change_busy: "Another change of this password is running. Wait a minute, then try the new password first.",
  account_missing: "That person's sign-in account was deleted in Supabase. Switch them off here, then add them again.",
  demo_account_fixed: "Everyone uses this demo account, so it cannot be changed. You can try it on a member you add.",
  nothing_pending: "There is no new password waiting. Make a new one.",
  not_found: "That person is not in your organisation.",
  not_resettable: "Change the owner's password under Your password.",
  unsupported_provider: "This server cannot do that for your kind of sign-in.",
  session_unavailable: "Could not renew the sign-in. Your session is kept. Try again.",
  signin_unavailable: "The sign-in service did not answer. Try again in a minute.",
  password_refused: "That new password was not accepted. Make a new one with 24 random characters.",
  team_key_missing:
    "The server needs a Supabase secret key for this. The guide under My team shows how to do it by hand.",
  key_from_environment: `${ENVIRONMENT_BANNER}. Change it there.`,
  key_not_there: "The key is not at its saved place. Plug in your key drive, then try again. Nothing changed.",
  key_not_saved:
    "The new key could not be saved at its place, so nothing changed. Check your key drive, then try again.",
  another_finhive_open: "Close the other FinHive first, then try again.",
  backup_failed: "The ledger could not be backed up, so the key was not rotated. Nothing changed.",
  ledger_busy: "The ledger is busy. Try again in a few seconds.",
  reencrypt_pending: "The new key is in place; restart FinHive to finish moving the ledger to it.",
  rotation_failed: "The key was not rotated. Try again, or restart FinHive.",
  invalid_address: "That is not a valid email address. Nothing was saved.",
  too_many_addresses: "At most 5 addresses can get the reminders. Remove one first.",
  not_hosted: "Reminder emails are for the hosted service only.",
  confirmation_failed: "That code is wrong or has expired. Send a new code.",
  email_not_configured: "Email is not set up on the server yet, so no code can be sent.",
  too_soon: "A code was sent a moment ago. Wait a minute before asking for another.",
  mail_failed: "The email could not be sent. Try again in a minute.",
  not_on_list: "That address is no longer on the list.",
  already_confirmed: "That address is already confirmed.",
  email_exists: "That email already has an account.",
  not_switchable: "The owner cannot be switched off.",
};

/** One plain sentence for a failed request. Never the server's detail text or the input. */
export function failureText(error: unknown): string {
  if (error instanceof ApiError) {
    const code = error.status === 429 && !(error.code in MESSAGES) ? "rate_limited" : error.code;
    return MESSAGES[code] ?? "That did not work. Try again.";
  }
  return "FinHive could not be reached. Try again.";
}

/** Codes that prove Supabase was not changed. */
const NOT_CHANGED = ["rate_limited", "password_refused"];

/** Q230: a failed `/password/saved` with Supabase sign-in. Says the old password works only when certain. */
export function savedFailureText(error: unknown): string {
  if (error instanceof ApiError && error.code === "password_change_busy") return failureText(error);
  if (error instanceof ApiError && error.code === "wrong_password") {
    // Another change may have gone through since this one started.
    return `${failureText(error)} If you changed it a moment ago, use the new one.`;
  }
  if (error instanceof ApiError && (error.status === 429 || NOT_CHANGED.includes(error.code))) {
    return `${failureText(error)} Your old password still works.`;
  }
  if (error instanceof ApiError && error.code === "password_changed_unfinished") {
    return "Your new password is set. Sign out, then sign in with it.";
  }
  return "We could not confirm the change. Try your new password first. If it does not work, use your old one.";
}

/** The sign-in notice after "Rotate now": every web session ended with the old sign-in key. */
export const ROTATED_NOTICE = "The encryption key was rotated. Sign in again.";
