# Windows test playbook (desktop, before a client zip)

## What it is

You test a pull request on a Windows PC from a git checkout, before Claude builds the zip for the client. The launcher, `run_windows.bat`, works the same in a checkout as in the zip. The only difference: the zip carries a built web app (`web\dist`), and a checkout does not. So you build it once, with Node.

You test on the demo ledger, in a new folder. The client's real ledger is not on this PC and is never used.

First used for PR #160 (the hosting stack, `feat/hosting-1-cloud-pilot`). For another PR, change the branch name in Part B.

## In everyday words

The zip is a packed suitcase. Before you pack it for the client, you try on the clothes straight from the wardrobe. If something does not fit, you fix it before you pack.

## A real example

The single-instance lock uses a Windows-only file lock. On the Mac it runs only with a faked Windows answer. Only a real Windows PC shows that a second start prints "FinHive is already open."

## The direct answer: the steps

### How to read this page on the PC

Open it in the PC's browser, and copy the commands from there:

https://github.com/K4nishk/FinHive/blob/feat/hosting-1-cloud-pilot/docs/testing/WINDOWS_TEST_PLAYBOOK.md

After Part B, the same file is also on the PC, at `C:\FHtest\docs\testing\WINDOWS_TEST_PLAYBOOK.md`.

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

### Part B: get the PR branch and build the web app (PowerShell)

Use a short path: the launcher warns above 150 characters. If `C:\FHtest` exists from an earlier test, delete it first (Part E).

```powershell
git clone https://github.com/K4nishk/FinHive.git C:\FHtest
cd C:\FHtest
git checkout feat/hosting-1-cloud-pilot
git log -1 --oneline
cd web
npm.cmd ci
npm.cmd run build
cd "..\src\Loan Manager"
.\run_windows.bat --smoke
```

- `git log` shows the newest commit of the PR. Send Claude its first 7 characters with your results.
- `npm.cmd run build` ends with no error.
- `--smoke` shows `SELFCHECK OK`, then `Smoke run passed.` The first run installs the packages, which takes a few minutes.

If a step fails, stop and send the output to Claude.

### Part C: create the accounts and start

```powershell
mkdir "$env:USERPROFILE\finhive-demo" -Force
$env:FINHIVE_DB_PATH = ""
.\.venv\Scripts\python.exe -m loan_manager.infrastructure.seed --db "$env:USERPROFILE\finhive-demo\demo.db" --replace
$env:FINHIVE_DB_PATH = "$env:USERPROFILE\finhive-demo\demo.db"
.\.venv\Scripts\python.exe -m loan_manager.infrastructure.auth.seed
```

- The first seed makes the demo ledger. It ends with `Seeded 31 demo loans`.
- The second seed asks for the owner, bookkeeper and viewer passwords, two times each. Use at least 12 characters. The window shows nothing while you type. These are test passwords for this folder only.

Then start FinHive:

```powershell
Remove-Item Env:FINHIVE_DB_PATH
.\run_windows.bat demo
```

- The desktop window opens. The web app is at http://127.0.0.1:8765/ . Sign in as `owner@finhive.local`.
- Do not run `demo-reset` during the test. It makes a new ledger without the accounts, and the web sign-in is refused.

### Part D: the checks

Write "pass", or "fail" with what you saw, after each check.

| # | Check | Expected result |
|---|---|---|
| 1 | Single instance. With the desktop open, run `.\run_windows.bat web demo` in a second PowerShell | It prints "FinHive is already open.", opens the browser on the desktop's web app, and starts nothing new |
| 2 | Close all FinHive windows. Run `.\run_windows.bat web demo`, then `.\run_windows.bat demo` | The web service runs in a minimised window titled "FinHive Web - close to stop". The desktop start prints "FinHive is already open." and the launcher pauses |
| 3 | Keep the web service on. Sign in as the owner in 3 browser tabs. On Account settings, change your password in one tab, and reset the viewer's password in another. Reload the other tabs | No "500" or "Something went wrong". If one appears, click again: it must work the second time. Write down how often you saw it |
| 4 | On Account settings, start a key backup and type a wrong owner password 5 times | The 6th try says "Too many attempts" |
| 5 | Key backup. Type the right password, download the backup, write down the 6 words, click "I wrote down the 6 words", then "Done" | The file `finhive-key-backup-<date>.json` downloads. The backup reminder goes away |
| 6 | Close everything. Start `.\run_windows.bat web demo`. Click "Rotate now" on Account settings | The rotation completes, and the loans still open |
| 7 | Close everything. Move the key file away. Then run the restore with the backup from check 5 (commands below) | It says the key does not read this ledger, and it names the newest `before-key-rotation-<date>.db` file. Then move the key file back |
| 8 | Shortcut. Right-click `run_windows.bat`, click "Send to > Desktop (create shortcut)". Start FinHive from the shortcut | The desktop window opens |
| 9 | Windows Terminal. If the PC uses Windows Terminal as its console, repeat check 1 there | Same result as check 1 |
| 10 | Paper print (web app). Open a report with many rows, click Print, and print to paper or to PDF | A4 portrait. The column headers repeat on each page. Each borrower has a centred heading, a Total row, and the report ends with a Grand Total. The Commission column fits on the page. Period reads like `3M` or `10D`. No row is cut in half at a page break |
| 11 | Day formula (desktop). In the desktop's **Calculator** tab, choose a loan, the unit **days** and a period of **30** | Interest = amount x rate x 30 / 36000. Example: 1,00,000 at 12% for 30 days gives **1,000.00** (the old formula gave 986.30) |

Commands for check 7 (PowerShell, in `C:\FHtest\src\Loan Manager`):

```powershell
Move-Item "data\encryption\master_key.key" "$env:USERPROFILE\master_key.key"
$backup = (Get-ChildItem "$env:USERPROFILE\Downloads\finhive-key-backup-*.json" | Sort-Object LastWriteTime | Select-Object -Last 1).FullName
$env:FINHIVE_DB_PATH = "$env:USERPROFILE\finhive-demo\demo.db"
.\.venv\Scripts\python.exe -m loan_manager.infrastructure.security.key_backup restore "$backup"
```

Type the 6 words when it asks. Then move the key file back:

```powershell
Remove-Item Env:FINHIVE_DB_PATH
Move-Item "$env:USERPROFILE\master_key.key" "data\encryption\master_key.key"
```

### Part E: clean up

1. Close all FinHive windows.
2. Delete `C:\FHtest` and `%USERPROFILE%\finhive-demo`.
3. Delete the key backup file from Downloads. It holds the test key only, but it is still a key.

## Takeaway

Send Claude the commit from Part B and the 11 results. If all pass, give your OK, and Claude builds the zip. A fail goes back to a fix first.
