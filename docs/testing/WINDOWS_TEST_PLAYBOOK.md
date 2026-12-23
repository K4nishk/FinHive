# Windows test playbook (before a client zip)

## What it is

You test a branch on a Windows PC from a git checkout, before Claude builds the zip for the client. The launcher, `run_windows.bat`, works the same in a checkout as in the zip. The only difference: the zip carries a built web app (`web\dist`), and a checkout does not. So you build it once, with Node.

FinHive is now a web app only. It runs on the PC and you use it in the browser.

You test on the demo ledger, in a new folder. The client's real ledger is not on this PC and is never used.

## In everyday words

The zip is a packed suitcase. Before you pack it for the client, you try on the clothes straight from the wardrobe. If something does not fit, you fix it before you pack.

## A real example

The single-instance lock uses a Windows-only file lock. On the Mac it runs only with a faked Windows answer. Only a real Windows PC shows that a second start prints "FinHive is already open."

## The direct answer: the steps

### Part A: one-time set-up (Windows PC)

Install these if the PC does not have them (PowerShell):

```powershell
winget install --id Git.Git -e --source winget
winget install --id Python.Python.3.13 -e --source winget
winget install --id OpenJS.NodeJS.22 -e --source winget
```

If the PC has no `winget`, use these installers with the default options:

1. Git for Windows: https://git-scm.com/download/win
2. Python 3.13 (3.11 and 3.12 also work): https://www.python.org/downloads/windows/ . Tick "Add python.exe to PATH".
3. Node.js 22 LTS: https://nodejs.org/en/download

Close PowerShell and open it again. Then check that each line shows a version:

```powershell
git --version
py -3.13 --version
node --version
npm.cmd --version
```

### Part B: get the branch and build the web app (PowerShell)

Claude gives you the branch name. Put it in the first line in place of `BRANCH-NAME`.

If `C:\FHtest` or `%USERPROFILE%\finhive-demo` exists from an earlier test, delete it first (Part E). Use a short path: the launcher warns above 150 characters.

```powershell
$branch = "BRANCH-NAME"
git clone https://github.com/K4nishk/FinHive.git C:\FHtest
cd C:\FHtest
git checkout $branch
git log -1 --oneline
cd web
npm.cmd ci
npm.cmd run build
cd "..\src\Loan Manager"
.\run_windows.bat --smoke
```

- `git log` shows the newest commit of the branch. Send Claude its first 7 characters with your results.
- `npm.cmd run build` ends with no error.
- `--smoke` shows `SELFCHECK OK`, then `Smoke run passed.` The first run installs the packages, which takes a few minutes.

If a step fails, stop and send the output to Claude.

### Part C: start and make the accounts

1. Start FinHive on the demo ledger:

   ```powershell
   .\run_windows.bat demo
   ```

2. Wait for the browser to open `http://127.0.0.1:8765/`. It shows **Create the owner's account**.
3. Type an email, for example `owner@example.test`. Type a password of at least 12 characters, two times. Click **Continue**. These are test passwords for this folder only.
4. Sign in with that email and password.
5. Make the bookkeeper and viewer accounts. Close the FinHive window, and run this in the same PowerShell window:

   ```powershell
   $env:FINHIVE_DB_PATH = "$env:USERPROFILE\finhive-demo\demo.db"
   .\.venv\Scripts\python.exe -m loan_manager.infrastructure.auth.seed
   Remove-Item Env:FINHIVE_DB_PATH
   ```

   It skips the owner, and asks for the bookkeeper and viewer passwords, two times each. The window shows nothing while you type.

6. Start FinHive again: `.\run_windows.bat demo`.

FinHive runs in a minimised window titled **FinHive Web - close to stop**. Close that window to stop FinHive.

### Part D: the checks

Write "pass", or "fail" with what you saw, after each check.

| # | Check | Expected result |
|---|---|---|
| 1 | Second start. With FinHive running, run `.\run_windows.bat` in the same folder | The browser opens a new tab on the running FinHive. No second window stays open |
| 2 | Second start on the demo. With FinHive running, run `.\run_windows.bat demo` | A window says "FinHive is already open on port 8765, and it may be showing another ledger than the one you asked for." and waits for Enter. The running FinHive is not changed |
| 3 | Keep FinHive running. Sign in as the owner in 3 browser tabs. On Account settings, change your password in one tab, and reset the viewer's password in another. Reload the other tabs | No "500" or "Something went wrong". If one appears, click again: it must work the second time. Write down how often you saw it |
| 4 | On Account settings, click **Download key backup** and type a wrong owner password 5 times | The 6th try says "Too many attempts" |
| 5 | Key backup. Type the right password, download the file, write down the 6 words, tick "I wrote down the 6 words", then click **Done** | The file `finhive-key-backup-<date>.json` downloads. The backup reminder goes away |
| 6 | Close the FinHive window. Run `.\run_windows.bat demo`. On Account settings, click **Rotate now**. Do not make a new key backup after it | The rotation completes. You sign in again, and the loans still open |
| 7 | Close the FinHive window. Move the key file away, then run the restore with the backup from check 5 (commands below) | **A refusal is the pass.** See the message table below. Then move the key file back |
| 8 | Shortcut. Right-click `run_windows.bat`, click "Send to > Desktop (create shortcut)". Start FinHive from the shortcut | The browser opens FinHive |
| 9 | Windows Terminal. If the PC uses Windows Terminal as its console, repeat check 2 there | Same result as check 2 |
| 10 | Paper print. Open a report with many rows, click Print, and print to paper or to PDF | A4 portrait. The column headers repeat on each page. Each borrower has a centred heading, a Total row, and the report ends with a Grand Total. The Commission column fits on the page. Period reads like `3M` or `10D`. No row is cut in half at a page break |
| 11 | Day formula. On the **Reports** tab, in **Calculator**, choose a loan, set Mode to **Daily**, a rate of **12** and a period of **30** | Interest = amount x rate x 30 / 36000. Example: 1,00,000 at 12% for 30 days gives **1,000.00** (the old formula gave 986.30) |
| 12 | Demo reset keeps the accounts. Close the FinHive window. Run `.\run_windows.bat demo-reset`. Sign in with the owner's email and password from Part C | The sign-in works, and the demo loans are new again |

FinHive asks the owner to give the key a place at the first sign-in. After that the key is not in
`data\encryption`: for check 7, **leave out the two `Move-Item` lines** and unplug the key drive,
or rename the key folder, instead. Plug it in, or rename it back, when the check is done.

Commands for check 7 (PowerShell, in `C:\FHtest\src\Loan Manager`):

```powershell
Move-Item "data\encryption\master_key.key" "$env:USERPROFILE\master_key.key"
$backup = (Get-ChildItem "$env:USERPROFILE\Downloads\finhive-key-backup-*.json" | Sort-Object LastWriteTime | Select-Object -Last 1).FullName
$env:FINHIVE_DB_PATH = "$env:USERPROFILE\finhive-demo\demo.db"
.\.venv\Scripts\python.exe -m loan_manager.infrastructure.security.key_backup restore "$backup"
```

The command picks the newest backup file in Downloads. Type the 6 words **of that file** when it asks.

| The window says | What it means | What to do |
|---|---|---|
| "Nothing was restored: the key in this backup does not read this ledger." Then it names the newest `before-key-rotation-<date>.db` file | **Pass.** The backup is older than the rotation in check 6 | Write "pass" |
| "Nothing was restored: that passphrase does not open this key backup." | The words do not belong to this file. This is not a result | Run it again with the words of the newest backup |
| "The key was restored. Start FinHive as usual." | This backup reads the ledger. It was made after the rotation, or check 6 did not rotate | Write "fail", and tell Claude which of the two. Run `Remove-Item "data\encryption\master_key.key"` before you move the old key back |
| "A key file is already in place, so nothing was written." | The key is still in `data\encryption` or at its saved place | Do the `Move-Item` line, or unplug the key drive, first |
| "FinHive is already open." | A FinHive window is open | Close it and run the command again |
| "The backup file could not be read." or "that file is not a FinHive key backup" | `$backup` does not point at a backup file | Run `$backup` to see the path |

Then move the key file back:

```powershell
Remove-Item Env:FINHIVE_DB_PATH
Move-Item "$env:USERPROFILE\master_key.key" "data\encryption\master_key.key"
```

### Part E: clean up

1. Close all FinHive windows.
2. Delete `C:\FHtest` and `%USERPROFILE%\finhive-demo`.
3. Delete the key backup file from Downloads. It holds the test key only, but it is still a key.

## Takeaway

Send Claude the commit from Part B and the 12 results. If all pass, give your OK, and Claude builds the zip. A fail goes back to a fix first.
