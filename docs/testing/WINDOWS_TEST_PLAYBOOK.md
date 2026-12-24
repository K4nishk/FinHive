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

This version tests the branch `stack/next-2`: the key on a pendrive, the web app only, Deposits, and the new names (securities, the folder `src\FinHive`, the ledger `finhive.db`). For another branch, change the first line.

If `C:\FHtest` or `%USERPROFILE%\finhive-demo` exists from an earlier test, delete it first (Part E). Use a short path: the launcher warns above 150 characters.

```powershell
$branch = "stack/next-2"
git clone https://github.com/K4nishk/FinHive.git C:\FHtest
cd C:\FHtest
git checkout $branch
git log -1 --oneline
cd web
npm.cmd ci
npm.cmd run build
cd "..\src\FinHive"
.\run_windows.bat --smoke
```

- `git log` shows the newest commit of the branch. Send Claude its first 7 characters with your results.
- If `npm.cmd ci` stops with `ECONNRESET`, the network failed. Run `npm.cmd ci` again before the build.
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
4. If FinHive asks you to sign in, use that email and password.
5. FinHive shows **Where should the master key live?** Do these steps:

   1. Plug in a pendrive and choose it. No pendrive? Choose **Another folder** and type `C:\FHkey`.
   2. Click **Continue**. Type the owner's password and click **Save the backup file**.
   3. Write down the 6 words. Type the two words that the screen asks for.
   4. Click **Save the key here and check it**. FinHive asks **Make a new key?** This is check N20.
   5. Click **Make a new key**, and sign in again.
   6. FinHive shows **Save a backup of the new key** before the app opens. Type the owner's password and click **Save the backup file**. Click **Reveal** and write down the 6 words. Tick **I wrote down the 6 words** and click **Done**. The first backup no longer opens this key.

6. Make the bookkeeper and viewer accounts. Keep the pendrive in. Close the FinHive window, and run this in the same PowerShell window:

   ```powershell
   $env:FINHIVE_DB_PATH = "$env:USERPROFILE\finhive-demo\demo.db"
   .\.venv\Scripts\python.exe -m finhive_app.infrastructure.auth.seed
   Remove-Item Env:FINHIVE_DB_PATH
   ```

   It skips the owner, and asks for the bookkeeper and viewer passwords, two times each. The window shows nothing while you type.

7. Start FinHive again: `.\run_windows.bat demo`.

FinHive runs in a minimised window titled **FinHive Web - close to stop**. Close that window to stop FinHive.

### Part D: the checks

Write "pass", or "fail" with what you saw, after each check. **Short of time? Do N1 to N21, then 1, 2, 8 and 12.** Those four use the launchers, which changed. The first tab says **Securities**: loans have a new name everywhere.

#### New in this version

Make the test file for N7 and N8 first (PowerShell). Its last row has no amount, on purpose:

```powershell
@"
borrower_name,borrower_group,depositor_name,depositor_group,amount,giving_date,due_date
Test Borrower,Test Group,Test Depositor,,100000,15/12/2026,15/06/2027
Second Borrower,Test Group,Second Depositor,,250000,16/12/2026,16/06/2027
Bad Row,Test Group,No Amount,,,16/12/2026,16/06/2027
"@ | Set-Content "$env:USERPROFILE\Downloads\deposits-test.csv"
```

| # | Check | Expected result |
|---|---|---|
| N1 | The key left the FinHive folder. In PowerShell, run `Test-Path "data\encryption\master_key.key"` | `False`. The file `master_key.key` is on the pendrive, or in `C:\FHkey` |
| N2 | A place inside FinHive is refused. On Account settings, click **Change location**, choose **Another folder** and type `C:\FHtest\key`. Then cancel | "That folder is inside the FinHive folder. Choose a place outside it." |
| N3 | The drive is missing. Close the FinHive window. Take the pendrive out, or rename `C:\FHkey` to `C:\FHkey-away`. Run `.\run_windows.bat demo` | **Plug in your key drive**. No securities or deposits show |
| N4 | The drive is back. Plug it in, or rename the folder back. Click **Look again** | FinHive opens, with no restart |
| N5 | The drive is needed only at the start. With FinHive open, take the pendrive out and open **Deposits** | FinHive still works. Plug the pendrive in again |
| N6 | On **Securities**, click **New security** and save a made-up row. On **Deposits**, click **New Deposit** and save the same row | The deposit's reference starts with `D`. It shows **Also in Securities**, and the security shows **Also in Deposits** |
| N7 | On **Import**, click **Import Deposits** and choose `deposits-test.csv` | "Preview of deposits-test.csv for Deposits", 2 new and 1 skipped. Nothing is saved yet |
| N8 | Click **Commit 2 rows** | Two new rows on **Deposits**. The number of rows on **Securities** is the same as before |
| N9 | Change one side only. Change the amount of the deposit from N6 | The security from N6 does not change. The two marks go away |
| N10 | The other roles. Sign in as the viewer, then as the bookkeeper. Open **Deposits**, then Account settings | The viewer sees deposits and cannot add one. Neither role sees where the key is kept |
| N11 | The drive is lost. Do N3 again, then click **The drive is lost or broken**. Choose the newest backup file from Part C. Type 6 wrong words first, then the right ones. For the new place, type `C:\FHkey2` | The wrong words are refused. The right words open FinHive, and the deposits are there |
| N12 | Close the FinHive window. Start it again with the old pendrive still out | FinHive opens with the key in `C:\FHkey2` |
| N13 | An update keeps the data. Do the steps under this table | The PowerShell window says "Your data from the older version was brought along." You sign in with the same account, and "Update Test" is there. The two `Test-Path` lines say `True`, then `False` |
| N14 | A Deposits report. Do the steps under the N13 steps | The figures match the ones in the steps. After you approve, the **Due on** date of the deposit is the same as before |
| N15 | PANs. Do the steps under the N14 steps | The PANs save, and only the owner can see a full one |
| N16 | Extend a deposit through Approvals. On **Deposits**, tick one row and click **Extend deposit**. Type `3` months, `12` for the interest and `0` for the commission. Click **Extend**. Then open **Approvals**, open the report and click **Approve** | Before you approve, **Due on** is the same. After it, **Due on** is 3 months later. On **Approvals**, tab **Approved**, click **Revert**: the old date is back |
| N17 | Paid off. On a deposit's row, open the menu at the end, click **Mark paid off**, type `12` and send it. Approve the report | The deposit leaves the Deposits list. **Revert** brings it back |
| N18 | A team member. On **Account settings**, under My team, click **Add a member**. Use a made-up email, the role bookkeeper and your own password. Write down the temporary password. Sign out, and sign in as the new member | FinHive asks for a new password before it shows anything else. After that, the member sees Securities and Deposits. When the owner clicks **Switch off**, the member cannot sign in |
| N19 | A bookkeeper adds a person. Sign in as a bookkeeper. On **People**, click **Add person**, and type a made-up name and `LKJPH2222G` | The person shows with a masked PAN. The bookkeeper has no **Show**, **Change** or **Remove** button |
| N20 | The offer of a new key, from Part C, step 5. It shows only once, after the first move of the key | After **Make a new key**, the sign-in page says "The encryption key was rotated. Sign in again." Account settings shows version 2 |
| N21 | Ask on deposits. It needs an API key and makes paid model calls: with no key, write "skipped, no API key". Do the steps under the N15 steps | The two lists are answered apart, and the proposed extension waits: no date moves |

Steps for N13 (PowerShell, in `C:\FHtest\src\FinHive`). They put the data where the older version kept it:

1. Close the FinHive window. Run `.\run_windows.bat`, without `demo`. Make the owner account, and save one security for the borrower "Update Test". Close the FinHive window.
2. Run these lines:

```powershell
New-Item -ItemType Directory -Force "..\Loan Manager" | Out-Null
Move-Item "data" "..\Loan Manager\data"
Rename-Item "..\Loan Manager\data\finhive.db" "loans.db"
git checkout -- data/settings.json
.\run_windows.bat
Test-Path "data\finhive.db"
Test-Path "..\Loan Manager\data\loans.db"
```

If "Update Test" is missing, stop and tell Claude. Do not delete anything.

Steps for N14 (sign in as the owner):

1. Open **Deposits**. Click **New Deposit**. Use any made-up names, with the amount `125000`. Save it.
2. Tick that deposit. Click **Report on 1 ticked**.
3. Type `12` for the interest rate and `0.15` for the commission rate. Keep **a month** and `90` days. Tick **TDS**.
4. Check the row: Interest 3,699, TDS 370, CHQ 3,329, Commission 555, Balance 3,144.
5. Click **The math**. Each sum is written out.
6. Click **Send for approval**, then **Open Approvals**. Open the report and click **Modify**.
7. Change the commission rate to `2.4`. The row shows Commission 740 and Balance 2,959. Click **Save changes**.
8. Click **Print**. The page shows the same figures. Click **Back**.
9. Click **Approve**, and approve again in the box. Then look at the deposit's **Due on** date.

Steps for N15 (sign in as the owner). Do N7 and N8 first, because they add the names. All the PANs are made up.

1. Make the test file (PowerShell):

```powershell
@"
Party,PAN
test borrower,ABCPD1234E
Second Borower,QWEPR5678T
Test Depositor,ABC123
Nobody Here,ZXCPV4321M
"@ | Set-Content "$env:USERPROFILE\Downloads\pan-test.csv"
```

2. Open **People**. Click **Import PANs** and choose `pan-test.csv`. It says 1 ready, 2 need you, 1 not found.
3. Tick line 3 ("Second Borower"), because it is the same person with a spelling slip. Line 4 has no usable PAN, so you cannot tick it.
4. Click **Save 2 PANs**. "test borrower" shows `ABCxxxxx4E` and "second borrower" shows `QWExxxxx8T`.
5. Click **Show** beside "test borrower". The full PAN shows, and hides again after 30 seconds. Open **PAN record** at the bottom: it lists the reveal.
6. Beside "test depositor", click **Add**, type `LKJPH1111G` and click **Save**.
7. Sign in as the bookkeeper. Open **People**. The PANs are masked. There is no **Show**, **Change**, **Remove** or **Import PANs** button. **Add person**, and **Add** beside a person with no PAN, are there.

Steps for N21 (sign in as the owner). Do N6 first, so the demo ledger holds a deposit. Note its id (it starts with `D`) and its amount.

1. Close the FinHive window. In `C:\FHtest\src\FinHive\.env`, put one line, `OPENROUTER_API_KEY=` followed by your key. Never send this file to anyone. Start `.\run_windows.bat demo` again.
2. Open **Ask FinHive** and ask: `What is the total amount of my securities, and of my deposits?` The two totals are shown apart, and never added into one.
3. Ask: `What is the interest on <the D id> at 12% for 3 months?` The answer is the amount x 3 / 100. Example: 1,25,000 gives 3,750.
4. Ask: `Extend <the D id> by 3 months at 12% interest and 0 commission.` A card says **Deposit** and that nothing has changed yet. **Due on** on **Deposits** is the same as before.
5. Do not click **Confirm**. Open **Approvals**: the extension waits there. Click **Reject**. Then delete the `.env` file.

If N3 or N11 shows any securities or deposits before the key is back, stop and tell Claude.

#### All versions

| # | Check | Expected result |
|---|---|---|
| 1 | Second start. With FinHive running, run `.\run_windows.bat` in the same folder | The browser opens a new tab on the running FinHive. No second window stays open |
| 2 | Second start on the demo. With FinHive running, run `.\run_windows.bat demo` | A window says "FinHive is already open on port 8765, and it may be showing another ledger than the one you asked for." and waits for Enter. The running FinHive is not changed |
| 3 | Keep FinHive running. Sign in as the owner in 3 browser tabs. On Account settings, change your password in one tab, and reset the viewer's password in another. Reload the other tabs | No "500" or "Something went wrong". If one appears, click again: it must work the second time. Write down how often you saw it |
| 4 | On Account settings, click **Download key backup** and type a wrong owner password 5 times | The 6th try says "Too many attempts" |
| 5 | Key backup. Type the right password, download the file, write down the 6 words, tick "I wrote down the 6 words", then click **Done** | The file `finhive-key-backup-<date>.json` downloads. The backup reminder goes away |
| 6 | Close the FinHive window. Run `.\run_windows.bat demo`. On Account settings, click **Rotate now**. Do not make a new key backup after it | The rotation completes. You sign in again, and the securities still open |
| 7 | Close the FinHive window. Move the key file away, then run the restore with the backup from check 5 (commands below) | **A refusal is the pass.** See the message table below. Then move the key file back |
| 8 | Shortcut. Right-click `run_windows.bat`, click "Send to > Desktop (create shortcut)". Start FinHive from the shortcut | The browser opens FinHive |
| 9 | Windows Terminal. If the PC uses Windows Terminal as its console, repeat check 2 there | Same result as check 2 |
| 10 | Paper print. Open a report with many rows, click Print, and print to paper or to PDF | A4 portrait. The column headers repeat on each page. Each borrower has a centred heading, a Total row, and the report ends with a Grand Total. The Commission column fits on the page. Period reads like `3M` or `10D`. No row is cut in half at a page break |
| 11 | Day formula. On the **Reports** tab, in **Calculator**, choose a security, set Mode to **Daily**, a rate of **12** and a period of **30** | Interest = amount x rate x 30 / 36000. Example: 1,00,000 at 12% for 30 days gives **1,000.00** (the old formula gave 986.30) |
| 12 | Demo reset keeps the accounts. Close the FinHive window. Run `.\run_windows.bat demo-reset`. Sign in with the owner's email and password from Part C | The sign-in works, and the demo securities are new again |

FinHive asks the owner to give the key a place at the first sign-in. After that the key is not in
`data\encryption`: for check 7, **leave out the two `Move-Item` lines** and unplug the key drive,
or rename the key folder, instead. Plug it in, or rename it back, when the check is done.

Commands for check 7 (PowerShell, in `C:\FHtest\src\FinHive`):

```powershell
Move-Item "data\encryption\master_key.key" "$env:USERPROFILE\master_key.key"
$backup = (Get-ChildItem "$env:USERPROFILE\Downloads\finhive-key-backup-*.json" | Sort-Object LastWriteTime | Select-Object -Last 1).FullName
$env:FINHIVE_DB_PATH = "$env:USERPROFILE\finhive-demo\demo.db"
.\.venv\Scripts\python.exe -m finhive_app.infrastructure.security.key_backup restore "$backup"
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
2. Delete `C:\FHtest`, `%USERPROFILE%\finhive-demo`, `C:\FHkey` and `C:\FHkey2`.
3. Delete `master_key.key` from the pendrive.
4. Delete `deposits-test.csv` and the key backup file from Downloads. It holds the test key only, but it is still a key.

## Takeaway

Send Claude the commit from Part B and the results. If all pass, give your OK, and Claude builds the zip. A fail goes back to a fix first.
