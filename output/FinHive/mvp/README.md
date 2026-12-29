# FinHive for Windows: the zip

**In one line:** download one zip, unzip it on any drive, and use FinHive in the browser on a Windows PC. Python 3.13 is the only other install.

FinHive runs on your PC, and you use it at http://127.0.0.1:8765/ . Only that PC can open it. To stop FinHive, close the minimised window **FinHive Web - close to stop**.

## Get started

1. Click `FinHive-web-mvp.zip` above, then click the download button (↓).
2. In Downloads, right-click the zip, then click **Properties**. If **Unblock** shows, tick it. Click **OK**.
3. Right-click the zip, then click **Extract All**. Type a drive, for example `E:\` or `C:\`, then click **Extract**. **Is FinHive on this PC already, from an older zip or from `git pull`?** Do Part 9 of the [guide](../../../docs/USE_ON_WINDOWS.md) instead. Never unzip over the old folder.
4. Open `START-HERE.html` in the new `FinHive` folder with Edge or Chrome, and follow its parts. It covers the install, the key, the import of your lists, the daily work, the backup and the data of an older version. The same guide is [FinHive on your Windows PC](../../../docs/USE_ON_WINDOWS.md).

> **Caution:** without the master key, or its backup file and the 6 words, nobody can read your data. Keep the backup apart from the key.

## What is in the zip

| Path | What it is |
|---|---|
| `START-HERE.html` | The user playbook |
| `BUILD.txt` | The commit and the date of this build |
| `src\FinHive\` | The program, with its launcher `run_windows.bat` |
| `finhive\`, `pyproject.toml` | The shared package that encrypts the ledger |
| `web\dist\` | The screens that you see in the browser, already built |

The zip holds no data, no keys and no passwords.

## Releases

| Date | Built from | What it holds | Checks before release |
|---|---|---|---|
| 2026-12-29 | `stack/next-15` `1d60980` | The same app as the row below. Part 9 of the guide is new: it takes a FinHive from `git pull`, or from an older zip, to this zip | The app files are the same as in the row below. From the unzipped bundle: the self-check, sign-in, moving the key, and a saved deposit. The copy block of Part 9 ran on made-up folders, on macOS with stand-ins for two Windows commands. **Not tested by hand on Windows:** this zip. |
| 2026-12-29 | `stack/next-14` `ee22b32` | The app of the row below. The guide now starts with the four locks and Windows drive encryption. The old product name is gone | On macOS: 9,805 server tests on SQLite. From the unzipped bundle: the self-check, sign-in, moving the key, and a saved deposit. **Not tested on Windows:** this zip, and the drive encryption steps. |
| 2026-12-28 | `stack/next-13` `0fe230d` | Everything in the row below, and: Ask FinHive uses the key saved in Account settings (in the build below it did not). A clear answer when FinHive locks during a question. The due date and the toolbar fit a phone | On macOS: 9,805 server tests on SQLite, 786 screen tests, 130 end-to-end checks, and an update from `stack/next-11` with made-up data. From the unzipped bundle: the self-check, sign-in, moving the key, and a saved deposit. **Not tested on Windows:** this zip. |
| 2026-12-28 | `stack/next-12` `a5d4818` | Everything in the row below, and: Lock, a lock after 15 minutes with no use, and Lock down. A security record for the owner. Ask FinHive's key saved encrypted, from Account settings. A text size for each person. Borrower and depositor names in capitals | On macOS: 9,759 server tests on SQLite, 779 screen tests, 130 end-to-end checks, and an update from the build below with made-up data. From the unzipped bundle: the self-check, sign-in, moving the key, and a saved deposit. **Not tested on Windows:** this zip. |
| 2026-12-28 | `stack/next-11` `5aeadc2` | Securities and Deposits, with import, export and warnings. Reports for both lists, saved report setups, approvals, extend and pay-off, print. People and PANs. A master key that lives outside FinHive, with a backup and 6 words. Three roles. Ask FinHive | On macOS: 9,835 server tests, 765 screen tests, 124 end-to-end checks, and a walk through the user playbook on the app from the zip, with made-up data. On Windows: Kanishk followed the test playbook up to step 6, on the build before this one. **Not tested on Windows:** this zip itself, and the later steps. |
| 2026-12-07 | development `2296d2c` | Older version, with the desktop app. Its zip was removed on 2026-12-29 and is only in the git history. Sign-in for three roles; Loans (filter, edit, import, export); Approvals with Modify; Reports; print | Windows CI passed on this commit's code (#152: the launcher and the desktop suite). On macOS, from the unzipped bundle: the self-check, a demo ledger, sign-in for the three roles. The zip itself is not yet run on Windows. |

**The release rule.** A zip goes here only after its features pass testing and the owner confirms them. While work continues towards the same milestone, a new build replaces that milestone's zip, and the table gets a new row. A new milestone gets a new zip next to the older one.
