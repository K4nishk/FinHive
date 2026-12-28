// Every sentence of the key screens, in one place so that the words are easy to change.
import { ApiError } from "@/api/client";
import type { KeyState } from "@/api/key";

export const TEXT = {
  chooseTitle: "Where should the master key live?",
  chooseLead: "This key opens your data. Keep it apart from FinHive. You can change this later, as the owner.",
  otherFolder: "Another folder",
  folderPath: "Folder path",
  passwordManager: "Password manager",
  passwordManagerNote: "Later. The place for it is ready.",
  insideFinHive: "Inside the FinHive folder",
  insideFinHiveNote: "Not allowed: the key and the data must not sit together.",
  removableNote: "Removable. FinHive locks at start when it is not plugged in.",
  driveNote: "Another drive.",
  networkNote: "A network drive. FinHive locks at start when it cannot be reached.",
  pcNote: "Always there, but anyone who copies this PC's disk gets the key and the data together.",
  besideFinHive:
    "Do not choose a folder that has the FinHive folder inside it: a copy of that folder would hold the key and your data together.",
  noAccessRules:
    "This drive cannot limit who can read the file (most pendrives cannot). Whoever holds the drive holds the key.",
  taken: "That folder holds another key. Choose an empty folder.",
  backupTitle: "Save a backup of the key",
  backupLead:
    "If that drive is lost, only the backup file and these 6 words can open your data. Keep them apart from the drive.",
  ownerPassword: "Owner's password",
  saveBackup: "Save the backup file",
  checkWords: "To check your copy, type word 2 and word 5",
  moveNow: "Save the key here and check it",
  moved: "The key was moved, read back and checked.",
  oldCopyLeft: "The old copy could not be removed. Delete it by hand: it still opens your data.",
  newKeyTitle: "Make a new key?",
  newKeyLead:
    "A copy of the old key may still be on this PC, for example in a backup. After a new key, that copy no longer opens your ledger, only old backups of it.",
  newKeyAfter: "You then sign in again and save a new backup: the one you just saved does not open the new key.",
  makeNewKey: "Make a new key",
  makingNewKey: "Making the new key...",
  notNow: "Not now",
  newBackupTitle: "Save a backup of the new key",
  newBackupLead:
    "The backup you saved before does not open the new key. Keep the new file and its 6 words apart from the key drive.",
  goOn: "Continue",
  readyTitle: "FinHive is ready",
  readyLead: "Plug in the drive when you start FinHive. After that you can take it out.",
  open: "Open FinHive",
  waitingTitle: "The owner has one step to do",
  waitingLead: "FinHive can be used once the owner has chosen where the master key is kept.",
  lockedTitle: "Plug in your key drive",
  lookAgain: "Look again",
  finhiveLocked: "FinHive is locked",
  lockedBy: {
    idle: "Nobody used FinHive for 15 minutes, so it locked itself.",
    manual: "Somebody locked FinHive.",
    lockdown: "FinHive is locked down, and everybody is signed out.",
  },
  keyForgotten: "FinHive has forgotten the key, and no data is open.",
  opensByItself: "Plug in your key drive. FinHive then opens by itself.",
  replug:
    "Take the key drive out and plug it in again: FinHive then opens with no password. Or open it with your password.",
  signInToOpen: "Plug in your key drive and open FinHive. It asks for your password.",
  openWithPassword: "Open with my password",
  lockNow: "Lock",
  lockedSignIn: "FinHive was locked. Sign in to go on.",
  idleWarning: "FinHive locks in 1 minute. Move the mouse to stay.",
  lockdownSteps: [
    "Disconnect this PC from the internet.",
    "Take out the key drive, and keep it with you.",
    "Do not open FinHive on this PC until somebody you trust has checked it.",
    "On a clean PC, install FinHive and bring your latest copy of the data folder. Then plug in the key drive.",
    "Sign in, then make a new key and a new key backup in Account settings.",
    "Change the password of each person, and look at the security record.",
  ],
  newKeyAdvised:
    "A copy of the first key may still be on this PC. Make a new key: click Rotate now, then download a new key backup.",
  driveLost: "The drive is lost or broken",
  stillMissing: "The key is still not there.",
  restoreTitle: "Open FinHive with the backup",
  restoreLead: "You need the backup file and its 6 words. Then choose a new place for the key.",
  backupFile: "Backup file",
  sixWords: "The 6 words, in order",
  newPlace: "New place for the key",
  restore: "Restore",
  keptTitle: "Where the master key is kept",
  keptNowhere: "In FinHive's own data folder. Choose a place outside it.",
  keptNote:
    "FinHive remembers only this location. The key itself is not in the FinHive folder. FinHive reads it at start and when you unlock it.",
  change: "Change location",
  changeTitle: "Change where the key is kept",
  activity: "Activity",
} as const;

export function lockedLead(state: KeyState): string {
  const where = state.saved_place ?? "the saved place";
  switch (state.reason) {
    case "damaged":
      return `FinHive found the key file in ${where}, but it is damaged. No data is open.`;
    case "wrong_key":
      return `The key in ${where} does not open this data. No data is open.`;
    case "location_unreadable":
      return "FinHive cannot read where the key is kept. No data is open.";
    case "unprotected":
      return `FinHive could not restrict who can read the key in ${where}. No data is open.`;
    case "start_failed":
      return "FinHive found the key but could not open the data. Close FinHive Web and start it again.";
    default:
      return `FinHive looked for the key in ${where} and did not find it. No data is open.`;
  }
}

/** The server's own fixed sentence (it holds no path and no value), or a plain fallback. */
export function keyFailure(error: unknown): string {
  if (!(error instanceof ApiError)) return "FinHive could not be reached. Try again.";
  if (error.status === 429) return "Too many tries. Wait a little, then try again.";
  if (error.code === "validation_failed") return "Check what you typed, then try again.";
  return error.message || "That did not work. Try again.";
}

/** A backup passphrase or typed words, one word each. */
export const wordsOf = (text: string): string[] =>
  text
    .trim()
    .toLowerCase()
    .split(/[\s.,]+/)
    .filter(Boolean);
