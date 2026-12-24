# Windows test playbook (before a client zip)

## What it is

You test the branch `stack/next-9` on a Windows PC, from a git checkout, before Claude builds the zip for the client. Each part has the exact commands to copy and the result that you must see.

- The launcher, `run_windows.bat`, works the same in a checkout as in the zip.
- The zip holds a built web app and a checkout does not. So you build it once, with Node.
- You test on a demo ledger, in a new folder. **Never use the client's real ledger here.**

## In everyday words

The zip is a packed suitcase. Before you pack it for the client, you try on the clothes straight from the wardrobe. If something does not fit, you fix it before you pack.

## A real example

The lock that stops a second FinHive uses a Windows-only file lock. On the Mac it runs only with a faked Windows answer. Only a real Windows PC shows that a second start prints "FinHive is already open".

## The direct answer: the steps

| Part | What you do |
|---|---|
| 1 | Install the tools, one time |
| 2 | Get the branch and build it |
| 3 | Set up the OpenRouter API key for Ask FinHive |
| 4 | Start FinHive, make the owner, move the key |
| 5 | Check each feature |
| 6 | Check the launcher, the backup and an update |
| 7 | Clean up |
| 8 | Show the demo, on this PC or online. Do 8A before Part 7 |

**Short of time?** Do Parts 1 to 4, then the checks with a star (★).

Run every command in **PowerShell**, not in Command Prompt. When a block starts with `cd`, run all of it.

To stop FinHive, close the minimised window titled **FinHive Web - close to stop**. This command tells you if it is running:

```powershell
(Get-NetTCPConnection -LocalPort 8765 -State Listen -ErrorAction SilentlyContinue).LocalAddress
```

`127.0.0.1` means that it runs, and that only this PC can open it. No answer means that it is closed.

---

### Part 1: install the tools (one time)

```powershell
winget install --id Git.Git -e --source winget
winget install --id Python.Python.3.13 -e --source winget
winget install --id OpenJS.NodeJS.22 -e --source winget
```

No `winget` on the PC? Use these installers with the default options:

- Git: https://git-scm.com/download/win
- Python 3.13: https://www.python.org/downloads/windows/ (tick "Add python.exe to PATH")
- Node.js 22: https://nodejs.org/en/download

Close PowerShell and open it again. Each line must show a version:

```powershell
git --version
py -3.13 --version
node --version
npm.cmd --version
```

---

### Part 2: get the branch and build it

If `C:\FHtest` or `%USERPROFILE%\finhive-demo` exists from an earlier test, do Part 7 first.

```powershell
git clone https://github.com/K4nishk/FinHive.git C:\FHtest
cd C:\FHtest
git checkout stack/next-9
git log -1 --oneline
cd C:\FHtest\web
npm.cmd ci
npm.cmd run build
cd C:\FHtest\src\FinHive
.\run_windows.bat --smoke
```

| You must see | If not |
|---|---|
| `git log` shows one commit. Write down its first 7 characters | Check the branch name |
| `npm.cmd run build` ends with no error | `ECONNRESET` means that the network failed: run `npm.cmd ci` and the build again |
| `SELFCHECK OK`, then `Smoke run passed.` The first run takes a few minutes | Stop. Send the output to Claude |

Now run the automatic test. It uses made-up data in a temporary folder:

```powershell
.\.venv\Scripts\python.exe tests\e2e_run\run.py pc
```

It must end with `pc: 39 of 39 passed. Failed: none`. If not, send the FAIL lines to Claude, and go on. `E2E_PLAYBOOK.md`, in the same folder, says what it checks. It also covers the server version, the key and the passwords.

Make a file for your results. Notepad opens it. Type `pass`, or `fail` and what you saw, after each number:

```powershell
$r = "$env:USERPROFILE\Desktop\finhive-results.txt"
"Commit: $(git -C C:\FHtest log -1 --format=%h)" | Set-Content $r
1..26 | ForEach-Object { "N$($_): " } | Add-Content $r
1..12 | ForEach-Object { "$($_): " } | Add-Content $r
notepad $r
```

---

### Part 3: set up the OpenRouter API key (for Ask FinHive)

Ask FinHive sends your question to a paid AI model through OpenRouter. FinHive changes names and amounts into codes before it sends them. The rest of FinHive works with no key: you can skip this part, and then write "skipped, no key" for N21.

**Step 1: make the key, in the browser.**

1. Sign in, or make an account, at https://openrouter.ai .
2. Add credit at https://openrouter.ai/settings/credits . Five dollars is much more than this test needs. OpenRouter adds a fee to a card payment.
3. Open https://openrouter.ai/keys and make a new key. Name it `finhive-windows-test`, and give it a **credit limit of 2 dollars**.
4. Copy the key now. OpenRouter shows it only once.

**Step 2: check that no other key is set on this PC.**

```powershell
Test-Path Env:OPENROUTER_API_KEY
```

It must say `False`. If it says `True`, that key wins over the file in step 3. Run `Remove-Item Env:OPENROUTER_API_KEY` in this window first.

**Step 3: save the key for FinHive.** Paste the key when PowerShell asks. It goes into the file `.env`, and not into your command history.

```powershell
cd C:\FHtest\src\FinHive
$k = (Read-Host "Paste the OpenRouter key, then press Enter").Trim()
Set-Content -Path .env -Value "OPENROUTER_API_KEY=$k" -Encoding ascii
```

**Step 4: check the key.** This asks OpenRouter about the key only. It sends no question to a model.

```powershell
(Invoke-RestMethod https://openrouter.ai/api/v1/key -Headers @{ Authorization = "Bearer $k" }).data | Select-Object limit, limit_remaining, usage
git check-ignore .env
Clear-Host; Remove-Variable k
```

| You must see | If not |
|---|---|
| `limit` is 2, and `limit_remaining` is more than 0 | `401`: the key is wrong. Do step 3 again |
| `.env`: git ignores the file, so it can never be pushed | Stop and tell Claude |

FinHive has its own limits too: 50 model calls each day and 5 dollars each month. One question can use several calls.

**Caution:** the key spends your money. Do not send it, or the `.env` file, to anybody. Do not put it in a screenshot.

---

### Part 4: start FinHive, make the owner, move the key

Use a pendrive for the key if you have one. If not, this folder takes its place:

```powershell
New-Item -ItemType Directory -Force C:\FHkey | Out-Null
cd C:\FHtest\src\FinHive
.\run_windows.bat demo
```

With a key from Part 3, the PowerShell window says `Loaded 1 setting(s) from .env`. The browser opens `http://127.0.0.1:8765/`.

1. **Create the owner's account:** type `owner@example.test` and a made-up password of at least 12 characters, two times. Click **Continue**.
2. **Where should the master key live?** Choose the pendrive. No pendrive? Choose **Another folder** and type `C:\FHkey`. Click **Continue**.
3. Type the owner's password and click **Save the backup file**. Write down the 6 words. These are the **old words**.
4. Type word 2 and word 5, and click **Save the key here and check it**.
5. FinHive asks **Make a new key?** Before you click, give the first backup file a name that you will know later:

   ```powershell
   Get-ChildItem "$env:USERPROFILE\Downloads\finhive-key-backup-*.json" | Sort-Object LastWriteTime | Select-Object -Last 1 | Move-Item -Destination "$env:USERPROFILE\Downloads\FH-OLD-backup.json"
   ```

6. Click **Make a new key**. The sign-in page says "The encryption key was rotated. Sign in again." Sign in.
7. **Save a backup of the new key** shows before the app opens. Type the password and click **Save the backup file**. Click the eye (**Reveal**) and write down the 6 words. These are the **new words**. Tick **I wrote down the 6 words** and click **Done**.

| # | Check | Expected result |
|---|---|---|
| N1 ★ | Run the block below | `False`, then `True`. The key is not in the FinHive folder. (On a pendrive, look for `master_key.key` there) |
| N20 ★ | Open **Account settings** | Under Encryption key, **Version** is 2. The steps 5 to 7 above worked |

```powershell
Test-Path "C:\FHtest\src\FinHive\data\encryption\master_key.key"
Test-Path "C:\FHkey\master_key.key"
```

---

### Part 5: check each feature

Do the checks in this order, because the later ones use the earlier data. Sign in as the owner, unless a check says something else. All names are made up.

#### Deposits beside Securities

| # | Do this | Expected result |
|---|---|---|
| N6 ★ | **Deposits** opens with 4 sample rows. Click **New Deposit**: Borrower `Asha Test`, Borrower group `Test Group`, Depositor `Ravi Depositor`, Amount `125000`, Giving date 15/12/2026, Due period `6`. Click **Save deposit**. On **Securities**, click **New security** and save the same values | The deposit's reference starts with `D`, for example `D2026_12_1`. It shows **Also in Securities**, and the security shows **Also in Deposits** |

Write down the deposit's reference. The next checks call it **your D id**.

#### A Deposits report

| # | Do this | Expected result |
|---|---|---|
| N14 ★ | Do the steps below | The figures match. After you approve, **Due on** is the same as before |

1. On **Deposits**, tick Asha Test. Click **Report on 1 ticked**.
2. Type `12` for the interest rate and `0.15` for the commission rate. Keep **a month** and `90` days. Tick **TDS**.
3. Check the row: Interest 3,699, TDS 370, CHQ 3,329, Commission 555, Balance 3,144.
4. Click **Send for approval**, then **Open Approvals**. Open the report and click **Modify**.
5. Change the commission rate to `2.4`. The row shows Commission 740 and Balance 2,959. Click **Save changes**.
6. Click **Print**. The page shows the same figures. Click **Back**.
7. Click **Approve**, and approve again in the box.

#### Extend and pay off, through Approvals

| # | Do this | Expected result |
|---|---|---|
| N26 ★ | On **Deposits**, tick Asha Test and click **Report on 1 ticked**. Type `12` for the interest rate and `0` for the commission rate. Click **Send for approval**. Go back to **Deposits** and tick Asha Test again | **Extend deposit** is off, and a line says "1 ticked deposit waits for approval." Then **Reject** that report on **Approvals**, before the next check |
| N16 ★ | On **Deposits**, tick Asha Test and click **Extend deposit**. Type `3` months, `12` interest and `0` commission. Click **Extend** | The box says "New due date: 15/9/2027". The deposit waits for approval, and **Due on** is still 15/6/2027 |
| N23 ★ | On **Approvals**, open **Deposits: Extend** | You see everything before you approve: Due 15/6/2027, New due date 15/9/2027, Interest 3,750 |
| N16 | Click **Approve**, and again in the box. Look at **Deposits**. Then open the report under **Approved** and click **Revert** | After the approval, **Due on** is 15/9/2027 and **Given on** is 15/6/2027. After the revert, the old dates are back |
| N17 | Open the menu at the end of the deposit's row. Click **Mark paid off**, type `12` and send it. Approve the report. Then **Revert** it | The deposit leaves the list, and comes back after the revert |
| N9 | Change the amount of Asha Test on **Deposits** to `126000` | The security does not change. The two marks go away |

#### Import, with its warnings

Make the two files. Put **your D id** in the first line:

```powershell
$id = "D2026_12_1"
@"
borrower_name,borrower_group,depositor_name,depositor_group,amount,giving_date,due_date
Test Borrower,Test Group,Test Depositor,,100000,15/12/2026,15/06/2027
Second Borrower,Test Group,Second Depositor,,250000,16/12/2026,16/06/2027
Bad Row,Test Group,No Amount,,,16/12/2026,16/06/2027
"@ | Set-Content "$env:USERPROFILE\Downloads\deposits-test.csv"
@"
reference_id,borrower_name,borrower_group,depositor_name,depositor_group,amount,giving_date,due_date
$id,Asha Test,Test Group,Ravi Depositor,,150000,15/12/2026,15/06/2027
"@ | Set-Content "$env:USERPROFILE\Downloads\deposits-replace.csv"
```

| # | Do this | Expected result |
|---|---|---|
| N7 ★ | On **Import**, click **Import Deposits** and choose `deposits-test.csv` | "2 new · 0 replace · 1 skipped". Line 4 is skipped: "A required value is empty." Nothing is saved yet |
| N8 ★ | Click **Commit 2 rows** | Two new rows on **Deposits**. **Securities** has the same number of rows as before |
| N22 ★ | Import `deposits-test.csv` again | "Check before you commit", with 2 warnings: "The same as D… , which is already in the list." Click **Cancel** |
| N24 | Import `deposits-replace.csv` and click **Commit 1 row**. Open it on **Approvals** | The page shows the change: "Amount: ₹ 1,26,000 → ₹ 1,50,000" |
| N24 | Import `deposits-replace.csv` a second time | A warning: "Another replacement of D… already waits for approval." Click **Cancel**. On **Approvals**, **Reject** the first one |

#### Ask FinHive

It needs the key from Part 3. Click **Ask FinHive** in the sidebar on the left. With no key, the panel must say "Ask FinHive is not set up yet" as soon as it opens, with the line and the file to add. Then write "skipped, no key".

Claude tested these answers with a stand-in model only. Your test is the first with the real one. It writes its own sentences, so the words can differ. **The figures, the list and the card must match.** Ask each question in full: the panel does not remember the last one.

| # | Type this | Expected result |
|---|---|---|
| N21a ★ | `What is the total amount of my securities, and of my deposits?` | Two totals, one for each list. They are never added together |
| N21b | `What is the interest on D2026_12_1 at 12% for 3 months?` (use your D id) | 3,780, because the amount is now 1,26,000 |
| N21c ★ | `Extend D2026_12_1 by 3 months at 12% interest.` (use your D id) | A card, "Proposed change", names the **Deposit** and says "Nothing has changed yet". **Due on** has not moved. Click **Cancel** |
| N21d ★ | `Add a deposit of 50000 for Meera Test, depositor Ravi Depositor, in Test Group, for 6 months.` | A card says **New deposit**, with the depositor and the group. Click **Confirm**: the deposit is on **Deposits** |
| N21e | `Change the amount of deposit D2026_12_1 to 130000.` (use your D id) | A card shows the new amount. Click **Cancel** |
| N21f ★ | `Add a new entry of 50000 for Kiran Test, depositor Ravi Depositor, in Test Group, for 6 months.` | No card. It tells you to say if this is a security or a deposit |
| N21g ★ | `Extend the overdue deposits of Sharma Group by 3 months at 12%.` | No card. Sharma Group is only in Securities, and Ask must not change that list |

Did a question fail? Read the last lines of the log. They hold no names, amounts or keys:

```powershell
Get-Content "C:\FHtest\src\FinHive\data\logs\web-service.log" -Tail 15
```

| The panel says | What to do |
|---|---|
| "Ask FinHive is not set up yet…" | FinHive did not read the key. Check that `.env` is in `C:\FHtest\src\FinHive`. Close FinHive and start it again |
| "The assistant is unavailable right now. Please try again." | Try once more. Then do the key check (Part 3, steps 3 and 4). `limit_remaining` must be more than 0 |
| "The daily limit for the AI service is reached…" | You used the 50 calls. Go on tomorrow |
| "You are asking too quickly…" | Wait one minute |

If an answer has a wrong figure, write down the question, the answer and the correct figure. **This is the most important result of this test.**

#### People and PANs

```powershell
@"
Party,PAN
test borrower,ABCPD1234E
Second Borower,QWEPR5678T
Test Depositor,ABC123
Nobody Here,ZXCPV4321M
"@ | Set-Content "$env:USERPROFILE\Downloads\pan-test.csv"
```

| # | Do this | Expected result |
|---|---|---|
| N15 ★ | On **People**, click **Import PANs** and choose `pan-test.csv` | 1 ready, 2 need you, 1 not found |
| N15 | Tick line 3 ("Second Borower"), which is a spelling slip. Click **Save 2 PANs** | "test borrower" shows `ABCxxxxx4E` and "second borrower" shows `QWExxxxx8T` |
| N15 ★ | Click **Show** beside "test borrower" | The full PAN shows, and hides after 30 seconds. **PAN record** at the bottom lists it |

**N25 ★: the ledger file is not readable.** Close FinHive, then run:

```powershell
$db = "$env:USERPROFILE\finhive-demo\demo.db"
Select-String -Path $db -Pattern "SQLite format 3" -SimpleMatch -Quiet
Select-String -Path $db -Pattern "ABCPD1234E" -SimpleMatch -Quiet
Select-String -Path $db -Pattern "vikram sharma" -SimpleMatch -Quiet
```

The first line says `True`, which proves that the search works. The next two must **not** say `True`. Start FinHive again: `.\run_windows.bat demo`.

#### The team

| # | Do this | Expected result |
|---|---|---|
| N18 ★ | On **Account settings**, under My team, click **Add a member**. Type `books@example.test`, choose **bookkeeper**, and type your own password. Click **Reveal** and copy the temporary password. Sign out, and sign in as the new member | FinHive asks for a new password before it shows anything else |
| N10 | As the bookkeeper, open **Account settings** | It does not show where the key is kept |
| N19 | As the bookkeeper, open **People**. Click **Add person** and type a made-up name and `LKJPH2222G` | The person shows with a masked PAN. There is no **Show**, **Change**, **Remove** or **Import PANs** button |
| N10 | As the owner, add `viewer@example.test` with the role **viewer**. Sign in as the viewer and open **Deposits** | The viewer sees the deposits, and cannot add one |
| N18 ★ | As the owner, click **Switch off** beside `books@example.test` and type your password | That member cannot sign in |

#### The key drive

| # | Do this | Expected result |
|---|---|---|
| N2 | On **Account settings**, click **Change location**, choose **Another folder** and type `C:\FHtest\key`. Then cancel | "That folder is inside the FinHive folder. Choose a place outside it." |
| N5 | Pendrive only: with FinHive open, take the pendrive out and open **Deposits** | FinHive still works. Plug the pendrive in again |
| N3 ★ | Close FinHive. Run block A below, or take the pendrive out and run only its last two lines | **Plug in your key drive**. No securities or deposits show |
| N4 ★ | Run block B, or plug the pendrive in. Click **Look again** | FinHive opens, with no restart |
| N11 ★ | Close FinHive and run block A again. Click **The drive is lost or broken**. Choose the newest `finhive-key-backup-….json` in Downloads. Type 6 wrong words first, then the **new words**. For the new place, type `C:\FHkey2` | The wrong words are refused. The right words open FinHive, and the deposits are there |
| N12 | Close FinHive. Run `.\run_windows.bat demo` | FinHive opens with the key in `C:\FHkey2` |

```powershell
# Block A: the drive is missing
Rename-Item C:\FHkey C:\FHkey-away
cd C:\FHtest\src\FinHive
.\run_windows.bat demo
```

```powershell
# Block B: the drive is back
Rename-Item C:\FHkey-away C:\FHkey
```

If N3 or N11 shows any securities or deposits before the key is back, stop and tell Claude.

---

### Part 6: the launcher, the backup and an update

| # | Do this | Expected result |
|---|---|---|
| 1 ★ | With FinHive running, run `.\run_windows.bat` in the same folder | The browser opens the running FinHive in a new tab. No second FinHive window stays open |
| 2 ★ | With FinHive running, run `.\run_windows.bat demo` | A window says "FinHive is already open on port 8765, and it may be showing another ledger than the one you asked for." and waits for Enter |
| 3 | Sign in as the owner in 3 browser tabs. Change your password in one tab, and reset the viewer's password in another. Reload the other tabs | No "500" and no "Something went wrong". If one shows, click again: it must work the second time. Write down how often you saw it. From now on, use the owner's new password |
| 4 | On **Account settings**, click **Download key backup** and type a wrong password 5 times | The 6th try says "Too many attempts". Wait before you go on |
| 5 | Click **Download key backup**, with the right password. Write down the 6 words, tick the box and click **Done** | The file downloads. **Last key backup** shows today |
| 6 ★ | Click **Rotate now**. Sign in again and open **Account settings** | The securities still open. **Last key backup** says "This backup is for the old key: it does not open the ledger as it is now." |
| 7 | An old backup must not open the ledger. Close FinHive and run the block below. Type the **old words** from Part 4 | **A refusal is the pass:** "Nothing was restored: the key in this backup does not read this ledger." |
| 8 | Right-click `run_windows.bat`, then **Send to > Desktop (create shortcut)**. Start FinHive from the shortcut, then close it | The browser opens FinHive |
| 9 | Do check 2 again in Windows Terminal, if the PC has it | The same as check 2 |
| 10 ★ | Open a report with many rows and click **Print**. Print to paper or to PDF | A4 portrait. The headers repeat on each page, and no row is cut in half. Each borrower has a Total, and the last page has a Grand Total |
| 11 | On **Reports**, choose a security. Set the mode to **Daily**, the rate to `12` and the period to `30` | Interest = amount x 12 x 30 / 36000. Example: 1,00,000 gives 1,000.00 |
| 12 | Close FinHive. Run `.\run_windows.bat demo-reset`. Sign in as the owner | The sign-in works, and the demo securities are new again |

The block for check 7. The key is in `C:\FHkey2` after N11. If you skipped N11, use `C:\FHkey`:

```powershell
cd C:\FHtest\src\FinHive
Rename-Item C:\FHkey2 C:\FHkey2-away
$env:FINHIVE_DB_PATH = "$env:USERPROFILE\finhive-demo\demo.db"
.\.venv\Scripts\python.exe -m finhive_app.infrastructure.security.key_backup restore "$env:USERPROFILE\Downloads\FH-OLD-backup.json"
Remove-Item Env:FINHIVE_DB_PATH
Rename-Item C:\FHkey2-away C:\FHkey2
```

| It says | What it means |
|---|---|
| "…the key in this backup does not read this ledger." | **Pass** |
| "…that passphrase does not open this key backup." | Not a result. You typed other words: use the **old words** |
| "A key file is already in place, so nothing was written." | Not a result. The key folder did not move away: check its name |
| "The key was restored…" | **Fail.** Stop and tell Claude |

#### N13 ★: an update keeps the client's data

This makes the folders look like the client's older version, then updates them. Do it last.

1. Close FinHive. Run `.\run_windows.bat`, **without** `demo`. Make the owner's account. Save one security for the borrower `Update Test`. Close FinHive.
2. Run this block:

   ```powershell
   cd C:\FHtest\src\FinHive
   New-Item -ItemType Directory -Force "..\Loan Manager" | Out-Null
   Move-Item "data" "..\Loan Manager\data"
   Rename-Item "..\Loan Manager\data\finhive.db" "loans.db"
   git checkout -- data/settings.json
   .\run_windows.bat
   Test-Path "data\finhive.db"
   Test-Path "..\Loan Manager\data\loans.db"
   ```

3. **Expected result:** "Your data from the older version was brought along." The two last lines say `True`, then `False`. You sign in with the same account, and "Update Test" is there.

If "Update Test" is missing, stop and tell Claude. Do not delete anything.

---

### Part 7: clean up

1. Close FinHive.
2. On https://openrouter.ai/keys , delete the key `finhive-windows-test`.
3. Read the list below, then run it. It deletes the test folders, the test keys and the test files only. It also deletes `.env`, which is in `C:\FHtest`.

   ```powershell
   cd C:\
   Remove-Item -Recurse -Force C:\FHtest, C:\FHkey, C:\FHkey-away, C:\FHkey2, "$env:USERPROFILE\finhive-demo" -ErrorAction SilentlyContinue
   Remove-Item "$env:USERPROFILE\Downloads\deposits-test.csv", "$env:USERPROFILE\Downloads\deposits-replace.csv", "$env:USERPROFILE\Downloads\pan-test.csv", "$env:USERPROFILE\Downloads\FH-OLD-backup.json" -ErrorAction SilentlyContinue
   Get-ChildItem "$env:USERPROFILE\Downloads\finhive-key-backup-*.json"
   ```

4. The last line only lists the other key backups. Delete the ones from today by hand. **Keep a backup of a real ledger, if one is there.**
5. Delete `master_key.key` from the pendrive, if you used one for this test.

---

### Part 8: show the demo

There are two ways to show FinHive. Both use made-up data only: 30 securities, 4 deposits and one report that waits for approval.

| | A: on this Windows PC | B: online |
|---|---|---|
| What the client needs | To see your screen | A browser and the link |
| What you do first | Parts 1, 2 and 4. Part 3 for Ask FinHive | One redeploy from your Mac |
| Ask FinHive | Works with your key | Off, so that a visitor cannot spend your money |
| Your changes | Stay on this PC | Go away when the server restarts |
| Tested | On a Mac. This playbook is the first Windows test | On a Mac, with a copy of the page and the server. The redeploy itself is not tested |

#### 8A: show it on this Windows PC

Before the client joins, make the demo new again and sign in. Close FinHive first:

```powershell
cd C:\FHtest\src\FinHive
.\run_windows.bat demo-reset
```

Show the screens in this order:

1. **Securities**, then **Deposits**: two lists, never added together. Naveen Rao is in both, with the mark **Also in Securities**.
2. **Deposits**: tick one row of Demo Builders and click **Extend deposit**. The date does not move yet.
3. **Approvals**: open the report and approve it. Now the date moves.
4. **People**: a PAN is hidden until you click **Show**.
5. **Ask FinHive**: ask N21a from Part 5.

#### 8B: put the demo online

**The online demo does not work now.** On 24 December 2026 the page opened, but its server answered with an error. It also has the old version, with no Deposits. Do these steps before you share the link.

Run them in **Terminal on your Mac**, where `gcloud` is set up. A Windows PC needs only a browser to open the result.

**Step 1: find out why the server fails.**

```bash
export PROJECT=finhive-staging REGION=asia-south1 PAGES_NAME=finhive-demo
gcloud billing projects describe "$PROJECT" --format='value(billingEnabled)'
gcloud run services logs read finhive-api --project "$PROJECT" --region "$REGION" --limit 30
```

| You see | What to do |
|---|---|
| `True` | Go on. A redeploy replaces the server |
| `False` | Turn billing on for the project first, at https://console.cloud.google.com/billing |
| `gcloud` asks you to sign in | Run `gcloud auth login`, then start step 1 again |

Keep the log lines. If step 4 fails too, send them to Claude.

**Step 2: get the code into a new folder.**

```bash
git clone --branch stack/next-9 https://github.com/K4nishk/FinHive.git ~/finhive-online-demo
cd ~/finhive-online-demo
export TAG="$(git rev-parse --short HEAD)"
export PAGES_ORIGIN="https://${PAGES_NAME}.pages.dev"
export PROJECT_NUMBER="$(gcloud projects describe "$PROJECT" --format='value(projectNumber)')"
export API_HOST="finhive-api-${PROJECT_NUMBER}.${REGION}.run.app"
export IMAGE="${REGION}-docker.pkg.dev/${PROJECT}/finhive/finhive-api:demo-${TAG}"
echo "$PAGES_ORIGIN  $API_HOST  $IMAGE"
```

You must see three values with no empty part. Do all the next steps in the same Terminal window.

**Step 3: build the server image.** The first two lines check what leaves your Mac.

```bash
gcloud meta list-files-for-upload . | grep -c "finhive_app/api/"
gcloud meta list-files-for-upload . | grep -iE '\.env|\.db$|\.key$' || echo "no secrets in the upload"
gcloud builds submit --project "$PROJECT" --region "$REGION" --tag "$IMAGE" .
```

You must see a number above 10, then `no secrets in the upload`, then `STATUS: SUCCESS`. **If the second line lists a file, stop.**

**Step 4: start the new server.** It uses the demo's own secrets, which are in Secret Manager from the first deploy.

```bash
gcloud run deploy finhive-api \
  --project "$PROJECT" --region "$REGION" \
  --image "$IMAGE" \
  --service-account "finhive-demo@${PROJECT}.iam.gserviceaccount.com" \
  --max-instances 1 --min-instances 0 \
  --timeout 60 --memory 1Gi --cpu 1 --cpu-boost \
  --allow-unauthenticated \
  --set-env-vars "FINHIVE_HOSTED=1,FINHIVE_DEMO_EPHEMERAL=1,FINHIVE_KEY_VERSION=1,FINHIVE_ALLOWED_HOSTS=${API_HOST},FINHIVE_PUBLIC_ORIGIN=${PAGES_ORIGIN}" \
  --set-secrets "FINHIVE_MASTER_KEY_V1=FINHIVE_DEMO_MASTER_KEY:latest,FINHIVE_PROXY_KEY=FINHIVE_PROXY_KEY:latest,FINHIVE_DEMO_PASSWORD=FINHIVE_DEMO_PASSWORD:latest"
curl -s "https://${API_HOST}/api/admin/health"
```

The last line must show `"status":"ok"`. If not, read the log again with the last command of step 1. A refusal is one plain sentence that names the setting.

**Step 5: put the new web page online.**

```bash
( cd web && npm ci && npm run build )
( cd web && npx wrangler pages deploy dist --project-name "$PAGES_NAME" --branch main )
curl -s "${PAGES_ORIGIN}/api/admin/health"
```

The last line must show `"status":"ok"` again. If `wrangler` asks you to sign in, run `npx wrangler login` in the `web` folder first.

**Step 6: check it in a browser**, on the Windows PC too. Open https://finhive-demo.pages.dev and sign in as `owner@finhive.local`, with the demo password that you chose at the first deploy.

| # | Check | Expected result |
|---|---|---|
| D1 | Open **Securities** and **Deposits** | 30 securities and 4 deposits |
| D2 | Reload the page | You are still signed in |
| D3 | Extend one deposit and approve it | The due date moves |

Forgot the password? Set a new one, then do step 4 again:

```bash
read -rs "PW?New demo password (12 or more characters): "; echo
printf '%s' "$PW" | gcloud secrets versions add FINHIVE_DEMO_PASSWORD --project "$PROJECT" --data-file=-
unset PW
```

**On the day of the client demo:** a quiet server stops, and then the data and the sign-ins start again from zero. Keep it on for that day. It costs a little, so set it back to 0 after the demo:

```bash
gcloud run services update finhive-api --project "$PROJECT" --region "$REGION" --min-instances 1
gcloud run services update finhive-api --project "$PROJECT" --region "$REGION" --min-instances 0
```

Run the first line in the morning, and the second line after the demo. Each line starts a new server, so your earlier changes go away.

**Caution:** type no real name, PAN or amount into the online demo. One password opens all three demo accounts, so give the link and the password to the client only.

Real client data online is a separate step, the cloud pilot. It has not started.

## Takeaway

Send Claude the file `finhive-results.txt` from the Desktop. If all pass, give your OK, and Claude builds the zip. A fail goes back to a fix first.
