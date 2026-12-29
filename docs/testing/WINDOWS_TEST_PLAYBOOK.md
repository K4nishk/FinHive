# Windows test playbook (FinHive from the zip, on drive E:)

## What it is

You run the full FinHive web app on a Windows PC and test it from start to end. You start from one zip file, or you build FinHive from GitHub. Everything goes on drive `E:`. Each part has the exact commands to copy and the result that you must see.

- FinHive runs on this PC only. You use it in the browser, at `http://127.0.0.1:8765/`.
- The PC needs Python 3.13, and an internet connection for the first start. It needs Git and Node.js only if you build from GitHub.
- You test with made-up data. **Never use the client's real ledger here.**

| Folder or file | What it holds |
|---|---|
| `E:\FinHive` | The program, its Python packages and the logs |
| `E:\FHdemo` | The test ledger, its sign-in accounts, the count of AI use and the downloaded packages |
| `E:\FHkey` | The master key, if you have no pendrive |
| `E:\FHfiles` | The test files and your results |

Three things stay on `C:`, because Windows or the browser puts them there: Python itself, temporary files, and what you download in the browser, such as a key backup.

## In everyday words

The zip is a packed suitcase. Before the client gets one, you open yours in a new room and try on everything in it. If something does not fit, Claude fixes it and packs again.

## A real example

The lock that stops a second FinHive uses a Windows-only file lock. On the Mac it runs only with a faked Windows answer. Only a real Windows PC shows that a second start prints "FinHive is already open".

## The direct answer: the steps

| Part | What you do |
|---|---|
| 1 | Install Python, one time |
| 2 | Put FinHive on `E:`, from the zip or from GitHub, and check it |
| 3 | Set up the OpenRouter API key for Ask FinHive |
| 4 | Start FinHive, make the owner, move the key |
| 5 | Check each feature |
| 6 | Check the launcher, the backup and an update |
| 7 | Clean up |
| 8 | Show the demo, on this PC or online. Do 8A before Part 7 |
| 9 | Start again with an empty ledger |

**Short of time?** Do Parts 1 to 4, then the checks with a star (★).

Run every command in **PowerShell**, not in Command Prompt. When a block starts with `cd`, run all of it.

To stop FinHive, close the minimised window titled **FinHive Web - close to stop**. This command tells you if it is running:

```powershell
(Get-NetTCPConnection -LocalPort 8765 -State Listen -ErrorAction SilentlyContinue).LocalAddress
```

`127.0.0.1` means that it runs, and that only this PC can open it. No answer means that it is closed.

---

### Did you already follow "Build FinHive on Windows"?

Then FinHive is on `E:`, and its key has moved. **Do not do Part 7 first, and do not do Parts 1, 2 and 4.** Do this instead:

1. Close FinHive. Run this block one time. It puts the test ledger on `E:` and makes your results file:

   ```powershell
   cd E:\FinHive\src\FinHive
   Add-Content -Path .env -Encoding ascii -Value "FINHIVE_DEMO_DB=E:\FHdemo\demo.db"
   New-Item -ItemType Directory -Force E:\FHfiles, E:\FHdemo | Out-Null
   $r = "E:\FHfiles\finhive-results.txt"
   "Built from: $(git -C E:\FinHive log -1 --format=%h)" | Set-Content $r
   1..26 | ForEach-Object { "N$($_): " } | Add-Content $r
   1..12 | ForEach-Object { "$($_): " } | Add-Content $r
   .\.venv\Scripts\python.exe tests\e2e_run\run.py pc
   .\run_windows.bat demo
   notepad $r
   ```

2. Make an owner for the test ledger. It has its own accounts, so your own ledger does not change.
3. FinHive does not ask about the key again. For N1, run `Test-Path "E:\FinHive\src\FinHive\data\encryption\master_key.key"`: it must say `False`. For N20, **Version** is 2 if you accepted **Make a new key**.
4. Go on with Part 3 for the AI key, if you have not added one. Then do Parts 5 and 6.
5. Where a block says `E:\FHkey`, use the folder that you chose, for example `E:\FinHive-key`. For check 7 of Part 6, use your **first** key backup file and its 6 words.

**Caution:** the two ledgers use one key. After N11, the key is in `E:\FHkey2`: keep that folder, because your own ledger needs it too. Part 7 deletes it, together with your own ledger.

---

### Part 1: install Python (one time)

First check drive `E:`:

```powershell
Get-Volume -DriveLetter E | Select-Object FileSystemType, SizeRemaining
```

It must say `NTFS`. **If it says `exFAT` or `FAT32`, stop.** FinHive locks its key and its sign-in files to your Windows account, and those drives cannot do that. Use another drive.

Then install Python:

```powershell
winget install --id Python.Python.3.13 -e --source winget
```

No `winget` on the PC? Use the installer from https://www.python.org/downloads/windows/ . Tick "Add python.exe to PATH". To put Python on `E:` too, choose **Customize installation** there and type `E:\Python313` as the location.

Close PowerShell and open it again. This must show `Python 3.13` and a number:

```powershell
py -3.13 --version
```

---

### Part 2: put FinHive on E: and check it

If `E:\FinHive`, `E:\FHdemo` or `E:\FHkey` exists from an earlier test, do Part 7 first.

Do 2A **or** 2B, not both. The two give the same folders, so all the later steps are the same.

#### 2A: from the zip

Copy `FinHive-web-app-test.zip` to `E:\`. Then unzip it:

```powershell
Unblock-File E:\FinHive-web-app-test.zip
Expand-Archive E:\FinHive-web-app-test.zip -DestinationPath E:\
New-Item -ItemType Directory -Force E:\FHfiles, E:\FHdemo | Out-Null
Get-Content E:\FinHive\BUILD.txt
```

#### 2B: build it from GitHub

Install Git and Node.js, one time:

```powershell
winget install --id Git.Git -e --source winget
winget install --id OpenJS.NodeJS.22 -e --source winget
```

No `winget`? Use https://git-scm.com/download/win and https://nodejs.org/en/download . Close PowerShell and open it again. Then get the code and build the web page:

```powershell
git clone --branch development https://github.com/K4nishk/FinHive.git E:\FinHive
cd E:\FinHive\web
npm.cmd ci
npm.cmd run build
New-Item -ItemType Directory -Force E:\FHfiles, E:\FHdemo | Out-Null
"Built from: development $(git -C E:\FinHive log -1 --format=%h)" | Set-Content E:\FinHive\BUILD.txt
Get-Content E:\FinHive\BUILD.txt
```

The build must end with no error. `ECONNRESET` means that the network failed: run the two `npm.cmd` lines again.

#### Both: the settings and the self-check

Make the settings file. It keeps the test ledger, the AI count and the downloaded packages on `E:`:

```powershell
cd E:\FinHive\src\FinHive
Set-Content -Path .env -Encoding ascii -Value @(
  "FINHIVE_DEMO_DB=E:\FHdemo\demo.db",
  "FINHIVE_SPEND_DIR=E:\FHdemo\spend",
  "PIP_CACHE_DIR=E:\FHdemo\pip-cache"
)
.\run_windows.bat --smoke
```

| You must see | If not |
|---|---|
| `BUILD.txt` shows `Built from:` and 7 characters | 2A: the zip is not complete, so copy it again. 2B: read the first error above |
| `Loaded 3 setting(s) from .env` | Run the settings block again |
| `SELFCHECK OK`, then `Smoke run passed.` The first run takes a few minutes | Stop. Send the output to Claude |

Now run the automatic test. It uses made-up data in a temporary folder:

```powershell
.\.venv\Scripts\python.exe tests\e2e_run\run.py pc
```

It must end with `pc: 39 of 39 passed. Failed: none`. If not, send the FAIL lines to Claude, and go on.

Make a file for your results. Notepad opens it. Type `pass`, or `fail` and what you saw, after each number:

```powershell
$r = "E:\FHfiles\finhive-results.txt"
Get-Content E:\FinHive\BUILD.txt | Set-Content $r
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

**Step 3: save the key for FinHive.** Paste the key when PowerShell asks. It goes into the file `.env`, and not into your command history. Run this block one time only.

```powershell
cd E:\FinHive\src\FinHive
$k = (Read-Host "Paste the OpenRouter key, then press Enter").Trim()
Add-Content -Path .env -Value "OPENROUTER_API_KEY=$k" -Encoding ascii
```

**Step 4: check the key.** This asks OpenRouter about the key only. It sends no question to a model.

```powershell
(Invoke-RestMethod https://openrouter.ai/api/v1/key -Headers @{ Authorization = "Bearer $k" }).data | Select-Object limit, limit_remaining, usage
Clear-Host; Remove-Variable k
```

| You must see | If not |
|---|---|
| `limit` is 2, and `limit_remaining` is more than 0 | `401`: the key is wrong. Run `notepad .env`, delete the line `OPENROUTER_API_KEY=`, save the file, and do step 3 again |

FinHive has its own limits too: 50 model calls each day and 5 dollars each month. One question can use several calls.

**Caution:** the key spends your money. Do not send it, or the `.env` file, to anybody. Do not put it in a screenshot.

---

### Part 4: start FinHive, make the owner, move the key

Use a pendrive for the key if you have one. If not, this folder takes its place:

```powershell
New-Item -ItemType Directory -Force E:\FHkey | Out-Null
cd E:\FinHive\src\FinHive
.\run_windows.bat demo
```

With a key from Part 3, the PowerShell window says `Loaded 4 setting(s) from .env`. The browser opens `http://127.0.0.1:8765/`.

1. **Create the owner's account:** type `owner@example.test` and a made-up password of at least 12 characters, two times. Click **Continue**.
2. **Where should the master key live?** Choose the pendrive. No pendrive? Choose **Another folder** and type `E:\FHkey`. Click **Continue**.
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
Test-Path "E:\FinHive\src\FinHive\data\encryption\master_key.key"
Test-Path "E:\FHkey\master_key.key"
```

---

### Part 5: check each feature

Do the checks in this order, because the later ones use the earlier data. Sign in as the owner, unless a check says something else. All names are made up.

#### Deposits beside Securities

| # | Do this | Expected result |
|---|---|---|
| N6 ★ | **Deposits** opens with 4 sample rows. Click **New Deposit**: Borrower `Asha Test`, Borrower group `Test Group`, Depositor `Ravi Depositor`, Amount `125000`, Giving date 15/12/2026, Due period `6`. Click **Save deposit**. On **Securities**, click **New security** and save the same values | The deposit's reference starts with `D`, for example `D2026_12_1`. It shows **Also in Securities**, and the security shows **Also in Deposits** |

Write down the deposit's reference. The next checks call it **your D id**.

#### Quick entry

These two rows are for this check only. Delete both after N33, because later checks look for one Asha Test.

| # | Do this | Expected result |
|---|---|---|
| N31 ★ | On **Deposits**, click **New Deposit**. Type `ash` in **Borrower**. Press the down arrow, then Enter | A list with `asha test` opens under the box. After Enter, **Borrower group** says `test group`. You did not type it |
| N32 ★ | Go on: Depositor `Ravi Depositor`, Amount `1000`, Giving date 01/12/2026. Click **Save and add another** | The window stays open, and the cursor is in **Borrower**. The group, the giving date and the due period are still there. The names and the amount are empty |
| N33 | Type `Kiran Test` in **Borrower**, `Ravi Depositor` in **Depositor** and `2000` in **Amount**. Click **Save deposit** | The window closes. The list has two new deposits with the same giving date. Now delete both: the **⋯** button of the row, then **Delete** |

#### A Deposits report

| # | Do this | Expected result |
|---|---|---|
| N14 ★ | Do the steps below | The figures match. After you approve, **Due on** is the same as before |

1. On **Deposits**, tick Asha Test. Click **Report on 1 ticked**. A window opens on the same tab.
2. Type `12` for the interest rate and `0.15` for the commission rate. Keep **a month** and `90` days. Tick **TDS**.
3. Check the row: Interest 3,699, TDS 370, CHQ 3,329, Commission 555, Balance 3,144. Choose **Both** as the mode: the period stays 90 days. Choose **Daily** again.
4. Click **Send for approval**. The window closes and you are still on **Deposits**. Open **Approvals**, open the report and click **Modify**.
5. Change the commission rate to `2.4`. The row shows Commission 740 and Balance 2,959. Click **Save changes**.
6. Click **Print**. FinHive asks **With Balance** or **Without Balance**. Choose **Without Balance**: the page has no Balance column. Click **With Balance** at the top: the column is back, with the same figures. Click **Back**.
7. Click **Approve**, and approve again in the box.

#### Saved report setups

| # | Do this | Expected result |
|---|---|---|
| N34 ★ | On **Deposits**, tick one deposit and click **Report on 1 ticked**. Type `12` and `0.15`, keep **a month** and `90` days, and tick **TDS**. Click **Save as setup**, type `Quarterly, 12%`, and click **Save setup** | **Saved setup** says `Quarterly, 12%` |
| N35 ★ | Close the window. Tick another deposit and click **Report on 1 ticked** | The rate boxes are empty. Choose `Quarterly, 12%` in **Saved setup**: the rates, the period and TDS fill in, and you see them before you send |
| N36 | Change the interest rate to `13` | **Saved setup** is empty again, because the figures are no longer that setup |
| N37 | Sign in as the bookkeeper and open the same window | The same setup is in the list |

#### Extend and pay off, through Approvals

| # | Do this | Expected result |
|---|---|---|
| N26 ★ | On **Deposits**, tick Asha Test and click **Report on 1 ticked**. Type `12` for the interest rate and `0` for the commission rate. Click **Send for approval**. On **Deposits**, tick Asha Test again | **Extend deposit** is off, and a line says "1 ticked deposit waits for approval." Then **Reject** that report on **Approvals**, before the next check |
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
"@ | Set-Content "E:\FHfiles\deposits-test.csv"
@"
reference_id,borrower_name,borrower_group,depositor_name,depositor_group,amount,giving_date,due_date
$id,Asha Test,Test Group,Ravi Depositor,,150000,15/12/2026,15/06/2027
"@ | Set-Content "E:\FHfiles\deposits-replace.csv"
```

| # | Do this | Expected result |
|---|---|---|
| N7 ★ | On **Import**, click **Import Deposits** and choose `deposits-test.csv` | "2 new · 0 replace · 1 skipped". Line 4 is skipped: "A required value is empty." Nothing is saved yet |
| N8 ★ | Click **Commit 2 rows** | Two new rows on **Deposits**. **Securities** has the same number of rows as before |
| N22 ★ | Import `deposits-test.csv` again | "Check before you commit", with 2 warnings: "The same as D… , which is already in the list." Click **Cancel** |
| N24 | Import `deposits-replace.csv` and click **Commit 1 row**. Open it on **Approvals** | The page shows the change: "Amount: ₹ 1,26,000 → ₹ 1,50,000" |
| N24 | Import `deposits-replace.csv` a second time | A warning: "Another replacement of D… already waits for approval." Click **Cancel**. On **Approvals**, **Reject** the first one |

#### Ask FinHive

It needs the key from Part 3. Click **Ask FinHive** in the sidebar on the left. With no key, the panel must say "Ask FinHive is not set up yet" as soon as it opens, and say where the owner can add a key. Then write "skipped, no key".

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
Get-Content "E:\FinHive\src\FinHive\data\logs\web-service.log" -Tail 15
```

| The panel says | What to do |
|---|---|
| "Ask FinHive is not set up yet…" | FinHive did not read the key. Check that `.env` is in `E:\FinHive\src\FinHive`. Close FinHive and start it again |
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
"@ | Set-Content "E:\FHfiles\pan-test.csv"
```

| # | Do this | Expected result |
|---|---|---|
| N15 ★ | On **People**, click **Import PANs** and choose `pan-test.csv` | 1 ready, 2 need you, 1 not found |
| N15 | Tick line 3 ("Second Borower"), which is a spelling slip. Click **Save 2 PANs** | "test borrower" shows `xxxxxxxx4E` and "second borrower" shows `xxxxxxxx8T` |
| N15 ★ | Click **Show** beside "test borrower" | The full PAN shows, and hides after 30 seconds. **PAN record** at the bottom lists it, with "by the owner" |

**N25 ★: the ledger file is not readable.** Close FinHive, then run:

```powershell
$db = "E:\FHdemo\demo.db"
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
| N19 | As the bookkeeper, open **People**. Click **Add person** and type a made-up name and `LKJPH2222G` | The person shows with `xxxxxxxx2G`. **Show** gives the full PAN. There is no **Change**, **Remove** or **Import PANs** button. The owner's **PAN record** says "by a bookkeeper" |
| N10 | As the owner, add `viewer@example.test` with the role **viewer**. Sign in as the viewer and open **Deposits** | The viewer sees the deposits, and cannot add one |
| N18 ★ | As the owner, click **Switch off** beside `books@example.test` and type your password | That member cannot sign in |

#### Lock, Lock down and the security record

Do these with the key on a pendrive.

| # | Do this | Expected result |
|---|---|---|
| N38 ★ | Click **Lock** at the top right | The page says **FinHive is locked**. No list is on the screen |
| N39 ★ | Take the pendrive out, wait for "Plug in your key drive", and plug it in again | FinHive opens by itself in a few seconds, with no password |
| N40 | Click **Lock** again, leave the pendrive in, and click **Open with my password** | FinHive asks for your email and password, and says that it was locked |
| N41 ★ | Do not touch the PC for 15 minutes | After 14 minutes a line says that FinHive locks in 1 minute. Then it locks |
| N42 | Type a wrong password one time, then sign in as the owner. Open **Account settings** and look at **Security record** | A line at the top says that there is something to check. The record shows the wrong password |
| N43 | Under **Ask FinHive's key**, paste your OpenRouter key and click **Save the key** | It says that a key is saved, encrypted. If the `.env` file has one too, it tells you which line to delete |
| N44 | Click **Lock down**, then **Lock down now** | The page shows six next steps. Every person must sign in again |

#### The four locks

Do these before the client's data goes in. `USE_ON_WINDOWS.md`, Part 1, has the steps.

| # | Do this | Expected result |
|---|---|---|
| N49 ★ | Open PowerShell **as administrator** and run `manage-bde -status` | `C:` and the drive with FinHive say `Fully Encrypted` or `Used Space Only Encrypted`, and `Protection On` |
| N50 ★ | Open the drive's recovery key on another device, or on the printed page | You can read all 48 digits |
| N51 ★ | Restart the PC. Plug in the key pendrive and start FinHive | FinHive opens. Windows did not ask you to unlock the drive with FinHive |
| N52 ★ | Open **Account settings** | The key is on the pendrive, and no line at the top asks for a new key |
| N53 ★ | Close FinHive, take the pendrive out, and start FinHive again | FinHive asks for the key drive. No name and no amount shows |

#### From a GitHub folder to the zip

Do these with made-up data first, on the test PC. `USE_ON_WINDOWS.md`, Part 9, has the steps.

| # | Do this | Expected result |
|---|---|---|
| N54 ★ | Do Part 9 from a folder that you made with `git clone` or `git pull` | The block says `OK: your data is copied`. The same people can sign in, and both lists have the same number of rows as before |
| N55 ★ | Run the block of Part 9 a second time | `STOP: FinHive is open`, or, with FinHive closed, `STOP: this FinHive already has a ledger`. Nothing changes |
| N56 | Look in the old folder | `FinHive-old\src\FinHive\data\finhive.db` is still there |

#### Text size and names in capitals

| # | Do this | Expected result |
|---|---|---|
| N45 ★ | Look at **Deposits**, **Securities** and **People** | Every borrower's and depositor's name is in capitals. Type a name in small letters in the search box: it is found |
| N46 ★ | Open **Account settings**. Under **Text size**, choose **Largest** for Values and **Large** for Headings. Open **Deposits** and a report | The text is larger, the columns are wider, and no amount is cut |
| N47 | Sign out, sign in again, then sign in as the bookkeeper | Your sizes are still there. The bookkeeper has their own |
| N48 | Print a report | The paper has its normal size, with the names in capitals |

#### The key drive

| # | Do this | Expected result |
|---|---|---|
| N2 | On **Account settings**, click **Change location**, choose **Another folder** and type `E:\FinHive\key`. Then cancel | "That folder is inside the FinHive folder. Choose a place outside it." |
| N5 | Pendrive only: with FinHive open, take the pendrive out and open **Deposits** | FinHive still works. Plug the pendrive in again |
| N3 ★ | Close FinHive. Run block A below, or take the pendrive out and run only its last two lines | **Plug in your key drive**. No securities or deposits show |
| N4 ★ | Run block B, or plug the pendrive in. Click **Look again** | FinHive opens, with no restart |
| N11 ★ | Close FinHive and run block A again. Click **The drive is lost or broken**. Choose the newest `finhive-key-backup-….json` in Downloads. Type 6 wrong words first, then the **new words**. For the new place, type `E:\FHkey2` | The wrong words are refused. The right words open FinHive, and the deposits are there |
| N12 | Close FinHive. Run `.\run_windows.bat demo` | FinHive opens with the key in `E:\FHkey2` |

```powershell
# Block A: the drive is missing
Rename-Item E:\FHkey FHkey-away
cd E:\FinHive\src\FinHive
.\run_windows.bat demo
```

```powershell
# Block B: the drive is back
Rename-Item E:\FHkey-away FHkey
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
| 11 | On **Securities**, tick a security and click **Report on 1 ticked**. A window opens on the same tab, and each dropdown opens under its box. Set the mode to **Daily**, the rate to `12` and the period to `30` | Interest = amount x 12 x 30 / 36000. Example: 1,00,000 gives 1,000.00 |
| 12 | Close FinHive. Run `.\run_windows.bat demo-reset`. Sign in as the owner | The sign-in works, and the demo securities are new again |

The block for check 7. The key is in `E:\FHkey2` after N11. If you skipped N11, use `E:\FHkey`:

```powershell
cd E:\FinHive\src\FinHive
Rename-Item E:\FHkey2 FHkey2-away
$env:FINHIVE_DB_PATH = "E:\FHdemo\demo.db"
.\.venv\Scripts\python.exe -m finhive_app.infrastructure.security.key_backup restore "$env:USERPROFILE\Downloads\FH-OLD-backup.json"
Remove-Item Env:FINHIVE_DB_PATH
Rename-Item E:\FHkey2-away FHkey2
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
   cd E:\FinHive\src\FinHive
   $older = "..\" + (.\.venv\Scripts\python.exe -c "from finhive_app.infrastructure.moved_data import OLD_APP_FOLDER; print(OLD_APP_FOLDER)")
   New-Item -ItemType Directory -Force $older | Out-Null
   Move-Item "data" "$older\data"
   Rename-Item "$older\data\finhive.db" "loans.db"
   New-Item -ItemType Directory -Force "data" | Out-Null
   Copy-Item "$older\data\settings.json" "data\settings.json"
   .\run_windows.bat
   Test-Path "data\finhive.db"
   Test-Path "$older\data\loans.db"
   ```

3. **Expected result:** "Your data from the older version was brought along." The two last lines say `True`, then `False`. You sign in with the same account, and "Update Test" is there.

If "Update Test" is missing, stop and tell Claude. Do not delete anything.

---

### Part 7: clean up

1. Close FinHive.
2. On https://openrouter.ai/keys , delete the key `finhive-windows-test`.
3. Copy `finhive-results.txt` to a safe place, if Claude does not have it yet.
4. Read the list below, then run it. It deletes the test folders, the test keys and the test files only. It also deletes `.env`, which is in `E:\FinHive`.

   ```powershell
   cd E:\
   Remove-Item -Recurse -Force E:\FinHive, E:\FHkey, E:\FHkey-away, E:\FHkey2, E:\FHkey2-away, E:\FHdemo, E:\FHfiles -ErrorAction SilentlyContinue
   Remove-Item "$env:USERPROFILE\Downloads\FH-OLD-backup.json" -ErrorAction SilentlyContinue
   Get-ChildItem "$env:USERPROFILE\Downloads\finhive-key-backup-*.json"
   ```

5. The last line only lists the other key backups. Delete the ones from today by hand. **Keep a backup of a real ledger, if one is there.**
6. Delete `master_key.key` from the pendrive, if you used one for this test.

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
cd E:\FinHive\src\FinHive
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

**Step 1: get the code into a new folder, and check that all is ready.** The check changes nothing.

```bash
git clone --branch development https://github.com/K4nishk/FinHive.git ~/finhive-online-demo
cd ~/finhive-online-demo
ops/demo_online.sh check
```

You must see `OK` on each line and `Ready` at the end. A line with `FAULT` says what to do.

| You see | What to do |
|---|---|
| `billing is off` | Turn billing on for the project first, at https://console.cloud.google.com/billing |
| `gcloud is not signed in` | Run `gcloud auth login`, then the check again |
| `wrangler (Cloudflare) is not signed in` | Run `npx wrangler@4 login`, then the check again |
| `the upload holds files that must stay on this Mac` | **Stop.** Send the file names to Claude |

**Step 2: put it online.**

```bash
ops/demo_online.sh deploy
```

It asks one question. Type `yes`. It builds the page and the server, starts the server, puts the page online and checks the result. It stops at the first failure and says what changed. You must see `All is right` at the end.

| You see | What to do |
|---|---|
| `the new server did not start` | The log is above that line. A refusal is one plain sentence that names the setting. Send it to Claude |
| `FINHIVE_PROXY_KEY is too short`, in that log | Send this line to Claude. The secret needs a longer value in two places |
| `the page does not reach the server`, or `the server refuses the page` | The line below it names the setting in the Cloudflare Pages project |
| `Cloudflare serves another version` | Wait a minute, then run `ops/demo_online.sh verify` |

**Step 3: check it in a browser**, on the Windows PC too. Open https://finhive-demo.pages.dev and sign in as `owner@finhive.local`, with the demo password that you chose at the first deploy.

| # | Check | Expected result |
|---|---|---|
| D1 | Open **Securities** and **Deposits** | 30 securities and 4 deposits |
| D2 | Reload the page | You are still signed in |
| D3 | Extend one deposit and approve it | The due date moves |
| D4 | Look at the top of each screen | It says "Demo with made-up data" |
| D5 | Open **Account settings** and try to change your password | FinHive says that everyone uses this account. Nothing changes |

Forgot the password? Set a new one, then do step 2 again:

```bash
read -rs "PW?New demo password (12 or more characters): "; echo
printf '%s' "$PW" | gcloud secrets versions add FINHIVE_DEMO_PASSWORD --project finhive-staging --data-file=-
unset PW
```

**On the day of the client demo:** a quiet server stops, and then the data and the sign-ins start again from zero. Keep it on for that day. It costs a little, so turn it off after the demo:

```bash
ops/demo_online.sh warm on
ops/demo_online.sh verify
ops/demo_online.sh warm off
```

Run the first two lines in the morning, and the last line after the demo. `warm on` and `warm off` each start a new server, so your earlier changes go away.

**To go back to the earlier version:**

```bash
ops/demo_online.sh rollback
```

It moves the server back to the last other version that started, then shows the three clicks that put the page back. After the first deploy of this playbook there is no good earlier version: the one before it is the one that fails now.

**Caution:** type no real name, PAN or amount into the online demo. One password opens all three demo accounts, so give the link and the password to the client only. Nobody can change that password in the demo, but a visitor can change or delete the made-up data. `warm on` or a new deploy brings it back.

The commands were tested with stand-ins for Google and Cloudflare. The first real run is yours.

Real client data online is a separate step, the cloud pilot. It has not started.

### Part 9: start again with an empty ledger

The test ledger has sample rows. To see FinHive as the client sees it on the first day, do Part 7, then Part 2 again up to `Smoke run passed.` Then start it **without** `demo`:

```powershell
cd E:\FinHive\src\FinHive
.\run_windows.bat
```

FinHive opens with no rows. The ledger is now `E:\FinHive\src\FinHive\data\finhive.db`. Make the owner's account and move the key, as in Part 4.

**Caution:** `E:\FHkey` is on the same drive as the ledger. That is fine for a test. With real data, keep the key on a pendrive, and its backup in another place. Do not put real data in this test build: wait for the zip that Claude builds after your OK.

## Takeaway

Send Claude the file `E:\FHfiles\finhive-results.txt`. If all pass, give your OK, and Claude builds the zip for the client. A fail goes back to a fix first.
