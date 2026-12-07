# Loan Manager web app: the Windows bundle

**One line:** download one zip, unzip it to `C:\`, and run the Loan Manager with its web app on a
Windows PC. Python is the only other install.

The web app runs inside the Loan Manager desktop app. While the desktop app is open, the web app
is at http://127.0.0.1:8765/ on the same PC. Close the desktop app and the web app stops. Other
PCs and phones cannot reach it.

This is not the older, paused MVP2 web app that the `--web` flag starts.

## Get started

1. Install Python 3.13 from https://www.python.org/downloads/. In the installer, tick
   **Add python.exe to PATH** and **py launcher**.
2. Click `FinHive-LoanManager-web-mvp.zip` above, then click the download button (↓).
3. In Downloads, right-click the zip, then click **Properties**. If **Unblock** shows, tick it.
   Click **OK**.
4. Right-click the zip, then click **Extract All**. Type `C:\` as the folder, then click
   **Extract**.
5. Open `C:\FinHive\START-HERE.html` in Edge or Chrome, and follow its steps.

`START-HERE.html` has every command, in order: bring the real data, run the self-check, start the
app, create the three accounts, sign in. Then it has a test checklist for each tab.

> **Caution:** back up the client's `data` folder and `.env` before you copy them into the bundle.
> The first start upgrades the ledger to a newer format.

## What is in the zip

| Path | What it is |
|---|---|
| `START-HERE.html` | The guide, as slides. Use the arrow keys. |
| `BUILD.txt` | The commit and the date of this build |
| `src\Loan Manager\` | The desktop app, with its launcher `run_windows.bat` |
| `finhive\`, `pyproject.toml` | The shared package that encrypts the ledger |
| `web\dist\` | The web app, already built |

The zip holds no data, no keys and no passwords. You create the accounts on your own PC.

## Releases

| Date | Built from | What it holds | Checks before release |
|---|---|---|---|
| 2026-12-07 | development `2296d2c` | Sign-in for three roles; Loans (filter, edit, import, export); Approvals with Modify; Reports; print | Windows CI passed on this commit's code (#152: the launcher and the desktop suite). On macOS, from the unzipped bundle: the self-check, a demo ledger, sign-in for the three roles. The zip itself is not yet run on Windows. |

**The release rule.** A zip goes here only after its features pass testing and the owner confirms
them. While work continues towards the same milestone, a new build replaces this zip at the same
link, and the table gets a new row. A new milestone gets a new zip next to this one.
