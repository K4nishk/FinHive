# Build FinHive on Windows, and use it

## What it is

**Do you have the zip?** Then use [FinHive on your Windows PC](USE_ON_WINDOWS.md): it needs no Git and no Node.js, and it works on any drive.

This page takes a new Windows PC from nothing to a FinHive that you can use. You get the code from GitHub, build it on drive `E:`, and open it in the browser. Allow about 30 minutes.

FinHive runs on this PC only. Another PC or phone cannot open it.

## In everyday words

You get a flat-pack cupboard from the shop, put it together at home, and lock it. After that, you only open the door each morning.

## A real example

Priya does the accounts on the office PC. She does steps 1 to 6 once. From the next day she double-clicks one icon, signs in, and adds a deposit.

## The steps

Run each block in **PowerShell**. Use the copy button at its top right.

**Caution:** use made-up data until the tests in [the test playbook](testing/WINDOWS_TEST_PLAYBOOK.md) have passed on Windows.

### Step 1: install the tools (one time)

```powershell
winget install --id Git.Git -e --source winget
winget install --id Python.Python.3.13 -e --source winget
winget install --id OpenJS.NodeJS.22 -e --source winget
```

Close PowerShell and open it again. Then check drive `E:` and the tools:

```powershell
(Get-Volume -DriveLetter E).FileSystemType
git --version
py -3.13 --version
node --version
```

You must see `NTFS` and three version numbers. **If you see `exFAT` or `FAT32`, stop.** FinHive cannot protect its key on such a drive.

No `winget`? Use these installers: https://git-scm.com/download/win , https://www.python.org/downloads/windows/ (tick "Add python.exe to PATH") and https://nodejs.org/en/download .

### Step 2: get the code and build it

`E:\FinHive` must not exist yet.

```powershell
git clone --branch development https://github.com/K4nishk/FinHive.git E:\FinHive
cd E:\FinHive\web
npm.cmd ci
npm.cmd run build
```

The last lines must say `built in`, with no error. A warning about large chunks is normal. `ECONNRESET` means that the network failed: run the two `npm.cmd` lines again.

### Step 3: set it up and check it

```powershell
cd E:\FinHive\src\FinHive
Set-Content -Path .env -Encoding ascii -Value @(
  "FINHIVE_SPEND_DIR=E:\FinHive-settings\spend",
  "PIP_CACHE_DIR=E:\FinHive-settings\pip-cache"
)
.\run_windows.bat --smoke
```

You must see `SELFCHECK OK`, then `Smoke run passed.` The first run takes a few minutes. It does not touch your data.

### Step 4: start FinHive

```powershell
cd E:\FinHive\src\FinHive
.\run_windows.bat
```

The browser opens `http://127.0.0.1:8765/`. The lists are empty, because this is your own ledger. To look around with sample data, run `.\run_windows.bat demo` instead. The two ledgers are separate, and each has its own accounts.

### Step 5: make the owner, and give the key a home

The key opens your data. Without it, nobody can read the ledger, so FinHive asks you to keep it in another place.

1. Type your email and a password of at least 12 characters, two times. Click **Continue**.
2. FinHive asks **Where should the master key live?** Choose a pendrive. No pendrive? Choose **Another folder** and type `E:\FinHive-key`.
3. Type your password and click **Save the backup file**. Write the 6 words on paper.
4. Type word 2 and word 5. Click **Save the key here and check it**.
5. FinHive offers **Make a new key**. Accept it, and sign in again.
6. Save the new backup file, and write down its 6 new words. The first backup does not open the new key.

**Caution:** the backup file is in your Downloads folder. Move it to a place that is not on this PC. Keep the 6 words apart from it.

### Step 6: make an icon

```powershell
$s = (New-Object -ComObject WScript.Shell).CreateShortcut("$([Environment]::GetFolderPath('Desktop'))\FinHive.lnk")
$s.TargetPath = "E:\FinHive\src\FinHive\run_windows.bat"
$s.WorkingDirectory = "E:\FinHive\src\FinHive"
$s.Save()
```

FinHive is ready to use.

## Each day

- **Start:** plug in the key drive, if you use one. Double-click **FinHive** on the desktop.
- **Stop:** close the minimised window **FinHive Web - close to stop**.
- **Add a person:** open **Account settings** and click **Add a member**. They sign in on this PC, and choose their own password the first time.

## Switch on Ask FinHive (if you want it)

Ask FinHive uses a paid AI service. Make a key at https://openrouter.ai/keys and give it a credit limit. As the owner, open **Account settings**, paste it under **Ask FinHive's key** and click **Save the key**. FinHive keeps it encrypted. **Caution:** the key spends your money. Do not send it to anybody.

## Get a newer version

**The simplest way is the zip.** It needs no Git, no Node.js and no build. Follow [Part 9 of the user guide](USE_ON_WINDOWS.md): it takes this folder, `E:\FinHive`, to the zip and keeps your data.

To stay with GitHub instead:

Close FinHive first. This copies your data, gets the new code and builds it. Your ledger stays where it is.

```powershell
Copy-Item -Recurse E:\FinHive\src\FinHive\data "E:\FinHive-data-$(Get-Date -Format yyyy-MM-dd-HHmm)"
cd E:\FinHive
git pull
cd E:\FinHive\web
npm.cmd ci
npm.cmd run build
```

Then start FinHive from the icon.

**Caution:** your ledger is in `E:\FinHive\src\FinHive\data`. Never delete `E:\FinHive` while you need that data. Part 7 of the test playbook deletes this folder, so do that test before you put in data that you want to keep.

## If something goes wrong

| What you see | What to do |
|---|---|
| "Python 3.11 to 3.13 is required" | Do step 1 again, then open a new PowerShell |
| The launcher stops with an error | It names the step. The log is `E:\FinHive\src\FinHive\data\logs\launcher.log` |
| The page says that the web app is not built | Do step 2 again, from `cd E:\FinHive\web` |
| "Plug in your key drive" | Plug it in, then click **Look again** |
| The browser cannot connect | Open the window **FinHive Web - close to stop** and read it |

## Takeaway

Do steps 1 to 6 once. After that, FinHive is one icon. To check every feature, use [the test playbook](testing/WINDOWS_TEST_PLAYBOOK.md).

These steps were checked on a Mac, from a new copy of the code. The Windows commands are not tested yet.
