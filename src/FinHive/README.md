# FinHive — MVP1

An application for managing informal personal securities. It runs on your computer and you use it in the browser. Built with Python (FastAPI, SQLite) and React.

---

## Quick Start

### macOS
```bash
bash run_mac.sh
```

### Windows
```
run_windows.bat
```

Both scripts handle virtual environment creation, dependency installation, and start FinHive at http://127.0.0.1:8765/ . The first start asks you to create the owner's account. Python 3.11 to 3.13 is required (3.13 recommended).

---

## Features

- **Securities**: add, sort, filter and edit securities in the browser.
- **Status**: Active, Overdue, Pending, Paidoff; computed at start-up and when the date changes.
- **Reports**: monthly, daily and combined interest calculator, print view.
- **Approvals**: interest reports are reviewed and approved before security records change.
- **Import / Export**: import CSV, export the ledger.
- **Accounts**: owner, bookkeeper and viewer; key backup and rotation.

---

## Requirements

- Python 3.11 to 3.13 (3.13 recommended)
- Internet connection (first run only, to install packages)

All Python dependencies are installed automatically by the launcher scripts.

---

## Data Storage

All data is stored locally in `./data/`:

```
data/
  finhive.db              ← SQLite database (primary store)
  logs/app.log          ← Application log
  backups/              ← Timestamped backups before destructive operations
  exports/              ← CSV/XLSX exports
  settings.json         ← AI settings
  auth/                 ← Accounts and the sign-in key
  encryption/           ← The master key, until the owner gives it a place (back it up)
  approval_recovery.tmp ← Crash recovery marker (auto-deleted after clean approval)
```

---

## Reference ID Format

Each security is assigned a unique reference ID: `YYYY_MM_<order>`

Example: `2026_03_001` — first security entered in March 2026.

---

## Interest Calculation

Calculations use the **extension period only** — the original security term is not included.

- **Monthly**: `Interest = (Amount × Rate × Months) / 1200`
- **Daily**: `Interest = (Amount × Rate × Days) / 36000` (the client's rule: a day is 1/30 of a month, so 30 days earn what one month earns)
- **TDS**: `0.1 × Interest` (when enabled)
- **CHQ Amount**: `Interest − TDS`

---

## Crash Recovery

If the application crashes during a report approval, an `approval_recovery.tmp` file is written. On next launch, a non-blocking warning is shown. Check the Pending Approval queue and verify security records before proceeding.

---

## Cross-Platform Data Sharing

The Windows end-user and macOS tester share data via git. Export securities to CSV, commit, and import on the other machine using the Import tab.

---

## User Guides

- [macOS set-up](../../docs/LOCAL_SETUP_MACOS.md)
- [Windows set-up](../../docs/LOCAL_SETUP_WINDOWS.md)

---

## Development

```bash
# Run tests
cd "src/FinHive"
python -m pytest tests/ -v --cov=finhive_app

# Run application
python -m finhive_app.web_service --open-browser
```

Coverage target: 85% (current: 89%)
