# FinHive on your Windows PC

## What it is

FinHive keeps your securities and deposits on your own PC. You use it in the browser. This page takes you from the zip to your first report, on any Windows 10 or 11 PC. Allow about 30 minutes for the first time, and some hours for Windows to encrypt the drives.

Only this PC can open FinHive. Another PC or phone cannot.

## In everyday words

FinHive is a locked cupboard for your ledger. The key does not stay in the cupboard: you keep it on a pendrive. If you lose the pendrive, a backup file and 6 words open the cupboard again.

## A real example

Priya does the accounts. She does Parts 1 to 4 once. She brings in the client list from Excel in Part 5. After that, she double-clicks one icon each morning, adds the new deposits, and sends a report for approval.

## The steps

Commands go into **PowerShell**. Use the Copy button of each block.

### Part 1: before you start

| You need | Why |
|---|---|
| Windows 10 or 11 | |
| Python 3.13, from https://www.python.org/downloads/windows/ | FinHive runs on it. In the installer, tick **Add python.exe to PATH** and **py launcher** |
| The internet, for the first start | FinHive downloads its packages one time |
| Two pendrives | The key is kept on one. The other holds a spare copy |
| About 1 GB free on the drive that you choose | |

Open PowerShell and check Python:

```powershell
py -3.13 --version
```

You must see `Python 3.13` and a number.

#### Your data has four locks

Two are on from the start. **You switch on the other two.**

| Lock | What it protects | Who switches it on | When |
|---|---|---|---|
| 1. Windows drive encryption | Everything on the PC's drives, if the PC or its disk is stolen | **You** | Now, before you unzip FinHive |
| 2. FinHive's encryption | The names, amounts and PANs in the ledger, also in a copy of the file | Always on | |
| 3. The key on a pendrive | A copy of the FinHive folder does not have the key with it | **You**, with **Rotate now** | Part 4 |
| 4. FinHive's own lock | The open ledger, when you leave the PC. FinHive forgets the key | On after 15 minutes. Use **Lock** to do it at once | Part 6 |

Each lock stops a different thing, so use all four. No lock helps while FinHive is open and somebody else controls the PC: lock FinHive and take the pendrive out when you stop work.

#### Switch on Windows drive encryption

Do this first. Then everything that FinHive writes later is on an encrypted drive.

1. Plug the PC into power.
2. Open **Settings**, then **Privacy & security**, then **Device encryption**. On Windows 10 it is **Settings**, **Update & Security**, **Device encryption**.

| What you see | What to do |
|---|---|
| **Device encryption** with a switch | Switch it on. Sign in with a Microsoft account if Windows asks: the recovery key is saved there |
| No such page, and the PC has Windows Pro | Use BitLocker, below |
| No such page, and the PC has Windows Home | This PC cannot encrypt its drives by itself. Use another PC for FinHive, or change to Windows Pro |

**With BitLocker (Windows Pro):**

1. Click **Start**, type `Manage BitLocker` and open it.
2. Next to `C:`, click **Turn on BitLocker**. Save the recovery key to a pendrive, and print it. If the PC is not new, choose **Encrypt entire drive**.
3. Does FinHive go on another drive, such as `E:`? Wait until `C:` is ready. Do the same for `E:`, then click **Turn on auto-unlock** for it. Without that, FinHive cannot start until you unlock `E:` by hand.

**Check it.** Click **Start**, type `PowerShell`, right-click it and click **Run as administrator**. Run this line:

```powershell
manage-bde -status
```

For `C:`, and for the drive where FinHive goes, you must see `Fully Encrypted` (or `Used Space Only Encrypted`) and `Protection On`. The encryption can take some hours. You can use the PC during that time, but wait for this result before you bring in your data.

**Caution:** Windows can ask for the recovery key after a repair or an update. Without it, you lose everything on the drive. Save it where you can reach it without this PC, and check that you can read it. A key in a Microsoft account is at https://account.microsoft.com/devices/recoverykey .

You now have two different keys: the **recovery key** opens the Windows drive, and the **master key** from Part 4 opens the FinHive ledger. Keep both, apart from the PC.

### Part 2: unzip and check

**Is FinHive on this PC already, from an older zip or from `git pull`?** Do not unzip yet. Go to Part 9: it tells you when to do this part.

1. In Downloads, right-click `FinHive-web-mvp.zip` and click **Properties**. If **Unblock** shows, tick it. Click **OK**.
2. Right-click the zip and click **Extract All**. Type the drive that you want, for example `E:\` or `C:\`. Click **Extract**. You now have a folder such as `E:\FinHive`.
3. Open that folder, then `src`, then `FinHive`. Click in the address bar at the top, type `powershell` and press Enter. A PowerShell window opens in the right folder.
4. Run the check:

```powershell
.\run_windows.bat --smoke
```

You must see `SELFCHECK OK`, then `Smoke run passed.` The first run takes a few minutes. It does not touch your data.

**Caution:** keep the folder on a normal Windows drive (`NTFS`), not on a pendrive, and not inside OneDrive.

### Part 3: start FinHive

1. In the folder `src\FinHive`, double-click `run_windows.bat`. If Windows shows "Windows protected your PC", click **More info**, then **Run anyway**.
2. The browser opens `http://127.0.0.1:8765/`.
3. For an icon: right-click `run_windows.bat`, then click **Send to** and **Desktop (create shortcut)**. On Windows 11, click **Show more options** first.

A small window named **FinHive Web - close to stop** stays open while FinHive runs. Close it to stop FinHive.

### Part 4: make the owner, and move the key

Drive encryption must be on before this: see Part 1.

1. The page shows **Create the owner's account**. Type an email and a password of at least 12 characters, two times. Click **Continue**. The email is only your sign-in name: FinHive sends nothing to it.
2. FinHive asks **Where should the master key live?** Choose the pendrive. No pendrive? Choose **Another folder** and type a folder outside FinHive, for example `E:\FinHive-key`.
3. Type your password and click **Save the backup file**. Write the 6 words on paper.
4. Type word 2 and word 5. Click **Save the key here and check it**.
5. FinHive offers **Make a new key**. Accept it, and sign in again.
6. Save the new backup file, and write down its 6 new words. The first backup does not open the new key.
7. Make one more copy of the key: copy the folder with the key from the pendrive to a **second pendrive**. Keep it in another place, for the day the first one breaks. Copy it again after each new key.

**Did you click Not now at step 5?** Your data is safe to use, but a copy of the first key may still be on this PC. FinHive shows a line at the top until you have made a new key. Click **Account settings**, then **Rotate now**, and do step 6 and step 7. Your entries stay the same.

**Caution:** without the key, or the backup file and its 6 words, nobody can read your data. Copy the backup file from Downloads to a place that is not on this PC. Keep the 6 words apart from it.

### Part 5: bring in your data

You can import a list of securities, a list of deposits, and a list of PANs. Each comes from a CSV file.

#### Get the file ready

1. Open your list in Excel. Use one file for securities and another file for deposits.
2. Put these names in the first line. The order does not matter.

| Column | Must be there? | What goes in it |
|---|---|---|
| `borrower_name` | Yes | The name |
| `amount` | Yes | Whole rupees, for example `125000`. No paise |
| `borrower_group` | No | The group |
| `depositor_name` | No | The name |
| `depositor_group` | No | The group |
| `giving_date` | No | Day first, for example `15/12/2026`, or `2026-12-15` |
| `due_date` | No | The same as the giving date |
| `reference_id` | No | Leave this column out for new rows. FinHive gives each row its own number |

3. Click **File**, then **Save As**, and choose **CSV UTF-8 (Comma delimited)**. One file can hold 10,000 rows and 5 MB.

FinHive also knows some other names, such as `Borrower`, `Group`, `Lender`, `Principal`, `Start date` and `Maturity date`. It does not read any other column. The preview tells you how many it left out.

#### Try it with a small file first

This block makes a file with 3 made-up rows in your Documents folder:

```powershell
@"
borrower_name,borrower_group,depositor_name,depositor_group,amount,giving_date,due_date
Test Borrower,Test Group,Test Depositor,,100000,15/12/2026,15/06/2027
Second Borrower,Test Group,Second Depositor,,250000,16/12/2026,16/06/2027
Bad Row,Test Group,No Amount,,,16/12/2026,16/06/2027
"@ | Set-Content "$([Environment]::GetFolderPath('MyDocuments'))\finhive-try.csv"
```

1. Open **Import** and click **Import Deposits**. Choose `finhive-try.csv` in Documents.
2. Read the preview. It says "2 new · 0 replace · 1 skipped". Line 4 has no amount, so FinHive skips it. Nothing is saved yet.
3. Click **Commit 2 rows**. The two rows are on **Deposits**.
4. Delete both: click the **⋯** button of the row, then **Delete**.

#### Import your own lists

1. Open **Import**. Click **Import Securities** or **Import Deposits**, and choose your file.
2. Read the preview before you commit:

| The preview says | What to do |
|---|---|
| **new** | These rows are added when you commit |
| **replace** | The row has the number of an entry that FinHive holds. The change waits on **Approvals** for the owner |
| **skipped** | The list gives the line and the reason. Correct the file and import those lines again |
| **Check before you commit** | The row looks like a copy of another one. If you did not mean it, click **Cancel** |
| Dates "can be read two ways" | FinHive read the day first. If your file has the month first, click **Cancel** and change the dates |

3. Click **Commit**. Then compare the number of rows in the list with your Excel file.

**Caution:** a file goes in one time. If you import it again, FinHive warns you, but it can still add every row a second time.

#### Import the PANs

Do this after the lists, because FinHive matches each PAN to a name that it already has.

1. Make a CSV file with two columns: `Party` and `PAN`.
2. As the owner, open **People** and click **Import PANs**. Choose the file.
3. FinHive shows which PANs are ready, which need you, and which names it did not find. Tick the ones that are right, and click **Save**.

Everybody sees only the last 2 characters of a PAN. The owner and a bookkeeper can click **Show** for the full PAN. FinHive keeps a record of that.

When the import is right, delete the CSV files from the PC, or keep them on a locked drive. FinHive encrypts its own ledger, but not your Excel files.

### Part 6: the daily work

#### Add an entry

1. Open **Securities** or **Deposits**. Click **New security** or **New Deposit**.
2. Start to type a name. FinHive shows the names that it knows. Press the down arrow and Enter, or click one. The group fills in.
3. Type the amount, and check the giving date.
4. Click **Save**. For the next entry of the same group and date, click **Save and add another**: the group, the giving date and the due period stay.

#### Make a report

1. Tick the rows, and click **Report on … ticked**.
2. Type the rates and the period, and tick **TDS** if it applies. The figures show below, before you send anything.
3. Do you use the same rates each time? Click **Save as setup** and give it a name, for example `Quarterly, 12%`. Next time, choose it in **Saved setup**. Everybody on this FinHive sees the same setups.
4. Click **Send for approval**.

#### Approve and print

1. As the owner, open **Approvals** and open the report.
2. Click **Modify** if a figure must change, then **Save changes**.
3. Click **Print**. For a deposits report, choose **With Balance** or **Without Balance**.
4. Click **Approve**. An extension or a pay-off changes the list only after this.

#### Make the text larger or smaller

Open **Account settings**. Under **Text size**, choose a size for **Values** and one for **Headings**: Small, Normal, Large or Largest. It changes every tab at once, only for you, and stays after you sign out. Printed reports keep their size.

#### Lock FinHive when you leave the PC

**Sign out does not lock the ledger.** It closes your session, but FinHive still has the key. Use **Lock** at the top right: FinHive forgets the key at once, for everybody.

FinHive also locks itself when nobody uses it for 15 minutes. It tells you one minute before.

| How it was locked | How to open it |
|---|---|
| By itself, the first or second time in a row, or with **Lock** | Take the pendrive out and plug it in again: no password. Or click **Open with my password** |
| By itself, the third time in a row | Plug in the pendrive and sign in. The count then starts again |
| With **Lock down** | Plug in the pendrive and sign in |

Work that you did not save is lost when FinHive locks.

#### If you think that somebody else is in FinHive or in this PC

As the owner, open **Account settings** and click **Lock down**. FinHive signs everybody out, forgets the key and shows the next steps. Take the pendrive out, and disconnect the PC from the internet.

The **Security record** on the same page shows sign-ins, wrong passwords, exports, full PANs shown and key changes. When you sign in, FinHive tells you if there is something new to check.

### Part 7: add your team

1. As the owner, open **Account settings**. Under My team, click **Add a member**.
2. Type a sign-in name in the form of an email, and choose the role.
3. FinHive shows a temporary password one time. Give it to that person. They choose their own password when they first sign in.

| Role | Can do |
|---|---|
| Owner | Everything, and the only one who approves |
| Bookkeeper | Adds entries, imports lists and sends reports for approval |
| Viewer | Reads only |

They sign in on this PC, one person at a time.

### Part 8: keep your data safe

Do this each week, and before you install a newer FinHive:

1. Close the window **FinHive Web - close to stop**.
2. Open PowerShell in `src\FinHive`, as in Part 2, and run this block. It copies your ledger to a folder beside FinHive:

```powershell
$to = "$((Get-Item ..\..\..).FullName.TrimEnd('\'))\FinHive-backup-$(Get-Date -Format yyyy-MM-dd-HHmm)"
Copy-Item -Recurse .\data $to
Test-Path "$to\finhive.db"
```

3. The last line must say `True`. Copy that folder to another drive.

The copy is encrypted, so it needs the key too. Keep the key backup file and its 6 words, but not in the same place.

**Do you change to a newer FinHive?** Copy your data as above, then do Part 9. Everybody signs in again one time after the change.

#### If the drive is not encrypted yet

Did you start to use FinHive before you did this? Do **Switch on Windows drive encryption** in Part 1 now. First make the backup above. Your entries stay the same.

**Caution:** your ledger is in `src\FinHive\data`. Never delete the FinHive folder while you need that data.

### Part 9: change from an older FinHive to this zip

Use this when FinHive is on this PC already, from an older zip or from GitHub with `git clone` or `git pull`. Your entries, accounts, passwords and key stay the same. The old folder is only read, so you can go back.

After this you do not need Git or Node.js for FinHive: a new version is a new zip.

**Example:** FinHive is in `E:\FinHive`, from `git pull`. That folder becomes `E:\FinHive-old`, the zip makes a new `E:\FinHive`, and your data is copied from the one to the other.

#### 1. Get ready

1. In the old FinHive, write down how many rows **Securities** and **Deposits** show. The number is at the bottom of each list.
2. Close the window **FinHive Web - close to stop**.
3. Make the backup in Part 8, in the old folder.
4. Is Windows drive encryption still off? Do that step of Part 1 now.
5. Close every PowerShell window and every File Explorer window that shows the old folder.

#### 2. Rename the old folder, then unzip

1. Open a new PowerShell window. Change the path if your folder is in another place:

```powershell
Rename-Item "E:\FinHive" "FinHive-old"
```

If it says that the folder is in use, a window is still open on it. Close it and run the line again.

2. Do Part 2 for the new zip, and extract it to the same drive. You now have `E:\FinHive` (new) and `E:\FinHive-old`. **Do not start the new FinHive yet.**

**Caution:** never unzip over the old folder, and do not run `git pull` in the new one.

#### 3. Copy your data

1. Open PowerShell in the **new** `src\FinHive`, as in Part 2.
2. Say where the old folder is. Change the path if yours is another one:

```powershell
$old = "E:\FinHive-old"
```

3. Run this block:

```powershell
& {
  $from = @("$old\src\FinHive") + @(Get-ChildItem "$old\src" -Directory -ErrorAction SilentlyContinue | ForEach-Object { $_.FullName }) |
    Where-Object { (Test-Path "$_\data\finhive.db") -or (Test-Path "$_\data\loans.db") } | Select-Object -First 1
  if (Get-NetTCPConnection -LocalPort 8765 -State Listen -ErrorAction SilentlyContinue) { "STOP: FinHive is open. Close it, then run this again."; return }
  if (-not (Test-Path .\run_windows.bat)) { "STOP: this is not the new src\FinHive folder."; return }
  if ((Test-Path "$old\src\FinHive\.env") -and (Select-String -Path "$old\src\FinHive\.env" -Pattern '^\s*FINHIVE_(DATA_DIR|DB_PATH)\s*=' -Quiet)) { "STOP: the old .env file keeps the ledger in another place. Nothing was copied. Ask for help."; return }
  if (-not $from) { "STOP: no ledger found in $old. Check the path."; return }
  if ((Test-Path .\data\finhive.db) -or (Test-Path .\data\loans.db)) { "STOP: this FinHive already has a ledger. Nothing was copied."; return }
  robocopy "$from\data" .\data /E /XF settings.json /NFL /NDL /NJH /NJS | Out-Null
  if ((Test-Path "$from\.env") -and -not (Test-Path .\.env)) { Copy-Item "$from\.env" .\.env }
  $name = if (Test-Path "$from\data\finhive.db") { "finhive.db" } else { "loans.db" }
  $copy = Get-FileHash ".\data\$name" -ErrorAction SilentlyContinue
  if ($copy -and $copy.Hash -eq (Get-FileHash "$from\data\$name").Hash) { "OK: your data is copied, and the ledger is the same as the old one." }
  else { "STOP: the copy is not complete. Do not start FinHive. Ask for help." }
}
```

4. It must say `OK: your data is copied`. If it says `STOP`, do what the line says. The old folder has not changed.

#### 4. Start it and check

1. Plug in the key pendrive, if your key is on one. Start FinHive, as in Part 3. The first start takes a few minutes.
2. Sign in with the same email and password as before.
3. Compare the number of rows in **Securities** and **Deposits** with the numbers that you wrote down. Open one entry and check it.
4. Does a line at the top ask you to make a new key? Open **Account settings** and click **Rotate now**. Save the new key backup, write down its 6 new words, and copy the key to the second pendrive again.
5. The desktop icon works as before if the new folder has the same place. If not, delete it and make a new one, as in Part 3.

**Caution:** if the page says **Create the owner's account**, your data did not come across. Create nothing. Close FinHive and tell the person who helps you with FinHive.

#### 5. Afterwards

- **Use only the new FinHive.** What you add there is not in the old folder.
- **To go back:** close FinHive, rename `FinHive` to `FinHive-new`, and rename `FinHive-old` to `FinHive`. Entries that you made after the change are not in it.
- **Keep the old folder for a month.** It holds an older copy of your ledger, so treat it like a backup. Before you delete it, check that a newer backup from Part 8 is on another drive.

### Part 10: switch on Ask FinHive (if you want it)

Ask FinHive answers questions about your lists. It uses a paid AI service on the internet, so each question costs a little money. FinHive replaces the names and amounts that it knows with codes before it sends a question. FinHive works without this.

1. Make a key at https://openrouter.ai/keys and give it a credit limit.
2. As the owner, open **Account settings**. Under **Ask FinHive's key**, paste the key and click **Save the key**. It works at once. FinHive keeps it encrypted and never shows it again.
3. Did you put a key in the `.env` file before? The page tells you. Open `src\FinHive\.env` in Notepad and delete the line that starts with `OPENROUTER_API_KEY=`.

**Caution:** the key spends your money. Do not send it to anybody.

### Part 11: if something goes wrong

| What you see | What to do |
|---|---|
| "Python 3.11 to 3.13 is required" | Install Python 3.13 (Part 1). Then open a new PowerShell window |
| The launcher stops with an error | It names the step. The log is `data\logs\launcher.log` |
| "FinHive is already open on port 8765" | FinHive runs already. Close the window **FinHive Web - close to stop**, then start it again |
| "Plug in your key drive" | Plug it in, then click **Look again** |
| "FinHive is locked" | See **Lock FinHive when you leave the PC** in Part 6 |
| The pendrive is lost | Click **The drive is lost or broken**. Choose the newest key backup file, type its 6 words, and choose a new place for the key |
| The browser cannot connect | Open the window **FinHive Web - close to stop** and read it. Its log is `data\logs\web-service.log` |
| "Too many attempts" at sign-in | Wait, then try again |

Never send the `data` folder, the key, the backup file, the 6 words or the `.env` file to anybody. A picture of the message is enough, without names or amounts.

## Takeaway

Do Parts 1 to 4 once, and import your lists in Part 5. After that, FinHive is one icon. Copy your data each week, and keep the key apart from the PC.
