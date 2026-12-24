# FinHive for Windows: the zip

**In one line:** download one zip, unzip it to `C:\`, and use FinHive in the browser on a Windows PC. Python 3.13 is the only other install.

> **Not here yet (2026-12-24):** the steps below are for the next zip, `FinHive-web-mvp.zip`. It goes here after the owner tests it on Windows. The zip here now, `FinHive-LoanManager-web-mvp.zip`, is the older version, where the web app runs inside a desktop app. For that one, follow the `START-HERE.html` inside it.

FinHive runs on your PC, and you use it at http://127.0.0.1:8765/ . Only that PC can open it. There is no desktop window. To stop FinHive, close the minimised window **FinHive Web - close to stop**.

## What you need

| Item | Why |
|---|---|
| Windows 10 or 11 | |
| Python 3.13 from https://www.python.org/downloads/ | In the installer, tick **Add python.exe to PATH** and **py launcher** |
| The internet, for the first start | FinHive downloads its packages one time |
| A pendrive, or a folder outside `C:\FinHive` | The master key must be kept outside the FinHive folder |

## Get started

1. **Do you already use an older version?** Close it. Copy its `data` folder to a safe place. Then rename `C:\FinHive` to `C:\FinHive-old`. Never unzip over the old folder.
2. Click `FinHive-web-mvp.zip` above, then click the download button (↓).
3. In Downloads, right-click the zip, then click **Properties**. If **Unblock** shows, tick it. Click **OK**.
4. Right-click the zip, then click **Extract All**. Type `C:\` as the folder, then click **Extract**.
5. Open `C:\FinHive\START-HERE.html` in Edge or Chrome, and follow its steps.

`START-HERE.html` has every command, in order:

- bring your data from the older version, and check the program
- start FinHive, make the owner's account and move the master key
- switch on Ask FinHive, only if you want it.

> **Caution:** without the master key, or its backup file and the 6 words, nobody can read your data. Keep the backup apart from the key.

## What is in the zip

| Path | What it is |
|---|---|
| `START-HERE.html` | The guide, as slides. Use the arrow keys |
| `BUILD.txt` | The commit and the date of this build |
| `src\FinHive\` | The program, with its launcher `run_windows.bat` |
| `finhive\`, `pyproject.toml` | The shared package that encrypts the ledger |
| `web\dist\` | The screens that you see in the browser, already built |

The zip holds no data, no keys and no passwords.

## Releases

| Date | Built from | What it holds | Checks before release |
|---|---|---|---|
| 2026-12-07 | development `2296d2c` | Older version, with the desktop app. Sign-in for three roles; Loans (filter, edit, import, export); Approvals with Modify; Reports; print | Windows CI passed on this commit's code (#152: the launcher and the desktop suite). On macOS, from the unzipped bundle: the self-check, a demo ledger, sign-in for the three roles. The zip itself is not yet run on Windows. |

**The release rule.** A zip goes here only after its features pass testing and the owner confirms them. While work continues towards the same milestone, a new build replaces that milestone's zip, and the table gets a new row. A new milestone gets a new zip next to the older one.
