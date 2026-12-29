// Account settings (lane W-ACCT, Q134 to Q153): passwords, team resets and the encryption key.
// Types come from the OpenAPI snapshot (rule 20). A generated password or passphrase is held in a
// component's state while its dialog is open, never in storage, a URL or a log.
import { request, requestJson } from "./client";
import type { components } from "./schema";

type Schemas = components["schemas"];

export type AccountInfo = Schemas["AccountResponse"];
export type PasswordKind = NonNullable<Schemas["PasswordChangeRequest"]["kind"]>;
export type GeneratedPassword = Schemas["GeneratedPasswordResponse"];
export type TeamMember = Schemas["TeamMember"];
export type KeyStatus = Schemas["KeyStatusResponse"];
export type KeyRotated = Schemas["KeyRotatedResponse"];
export type KeyBackup = Schemas["KeyBackupResponse"];
export type KeyReminders = Schemas["ReminderAddressesResponse"];

export function getAccount(): Promise<AccountInfo> {
  return requestJson<AccountInfo>("/api/account");
}

/** A wrong current password is 400 `wrong_password` (not 401: that would end the session). */
export function changeMyPassword(currentPassword: string, kind: PasswordKind): Promise<GeneratedPassword> {
  return requestJson<GeneratedPassword>("/api/account/password", {
    method: "POST",
    body: { current_password: currentPassword, kind },
  });
}

/** 204. Local sign-in: no body, and its first sign-in then makes the pending password current. Supabase
 * (Q230): send both passwords; the change happens now and every session of this person ends. */
export async function confirmPasswordSaved(passwords?: Schemas["PasswordSavedRequest"]): Promise<void> {
  await request("/api/account/password/saved", { method: "POST", body: passwords });
}

/** Owner only. `can_add` is false when the server has no Supabase admin key. */
export function getTeam(): Promise<Schemas["TeamResponse"]> {
  return requestJson<Schemas["TeamResponse"]>("/api/account/team");
}

export type NewMemberRole = Schemas["MemberAddRequest"]["role"];

/** Owner only (Q226). The answer is the temporary password, once. 409 `email_exists`. */
export function addMember(
  email: string,
  role: NewMemberRole,
  ownerPassword: string,
  kind: PasswordKind,
): Promise<GeneratedPassword> {
  return requestJson<GeneratedPassword>("/api/account/team", {
    method: "POST",
    body: { email, role, current_password: ownerPassword, kind },
  });
}

/** Owner only, 204. Off ends that person's sessions at once and stops their sign-in. */
export async function setMemberActive(userId: string, active: boolean, ownerPassword: string): Promise<void> {
  await request(`/api/account/team/${encodeURIComponent(userId)}/${active ? "on" : "off"}`, {
    method: "POST",
    body: { current_password: ownerPassword },
  });
}

/** Owner only: immediate; that member's sessions end. The OWNER's own password first (Q182): a wrong one
 * is 400 `wrong_password`, counted like a failed sign-in. */
export function resetMemberPassword(
  userId: string,
  ownerPassword: string,
  kind: PasswordKind,
): Promise<GeneratedPassword> {
  return requestJson<GeneratedPassword>(`/api/account/team/${encodeURIComponent(userId)}/password`, {
    method: "POST",
    body: { current_password: ownerPassword, kind },
  });
}

/** Owner only. */
export function getKeyStatus(): Promise<KeyStatus> {
  return requestJson<KeyStatus>("/api/account/key");
}

/** Owner only. Every web session ends when it succeeds (the sign-in key rotates too). */
export function rotateKey(): Promise<KeyRotated> {
  return requestJson<KeyRotated>("/api/account/key/rotate", { method: "POST" });
}

/** Owner only, with the owner's own password (Q182): the file and its words are the key in clear. */
export function exportKeyBackup(ownerPassword: string): Promise<KeyBackup> {
  return requestJson<KeyBackup>("/api/account/key/backup", {
    method: "POST",
    body: { current_password: ownerPassword },
  });
}

/** Owner only, 204: "I wrote down the 6 words". Only this clears `backup_due` (Q183). */
export async function confirmKeyBackupSaved(): Promise<void> {
  await request("/api/account/key/backup/saved", { method: "POST" });
}

/** Owner only (Q199): who gets the hosted key's rotation reminder emails. Addresses travel in bodies only. */
export function getKeyReminders(): Promise<KeyReminders> {
  return requestJson<KeyReminders>("/api/account/key/reminders");
}

/** Owner only (Q203): the code that a waiting address was emailed. 400 `confirmation_failed` for every reason. */
export function confirmKeyReminder(address: string, code: string): Promise<KeyReminders> {
  return requestJson<KeyReminders>("/api/account/key/reminders/confirm", {
    method: "POST",
    body: { recipient: address, code },
  });
}

/** Owner only (Q203): a new code for a waiting address (409 `email_not_configured`, 429 `too_soon`). */
export function resendKeyReminderCode(address: string): Promise<KeyReminders> {
  return requestJson<KeyReminders>("/api/account/key/reminders/resend", {
    method: "POST",
    body: { recipient: address },
  });
}

/** Owner only: replaces the whole list. A new address is saved as waiting and gets one email with a code. 400 `invalid_address` or `too_many_addresses` leaves it as it was. */
export function putKeyReminders(addresses: string[]): Promise<KeyReminders> {
  return requestJson<KeyReminders>("/api/account/key/reminders", { method: "PUT", body: { addresses } });
}
