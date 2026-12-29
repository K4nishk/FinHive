// The offer made a new key (Q228), so the backup the owner saved no longer opens the ledger (Q214).
// This carries that over the sign-out, in this tab only. It holds no secret.
const NAME = "finhive.newKeyBackup";

export const newKeyBackupOwed = () => sessionStorage.getItem(NAME) !== null;
export const oweNewKeyBackup = () => sessionStorage.setItem(NAME, "1");
export const clearNewKeyBackup = () => sessionStorage.removeItem(NAME);
