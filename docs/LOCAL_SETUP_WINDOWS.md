# Local Setup — Windows

Starting from nothing? Use [Build FinHive on Windows, and use it](BUILD_AND_USE_WINDOWS.md). This page is the reference.

## FinHive on this PC

This is what most people need. FinHive runs on your PC and you use it in the browser. Run the
launcher from `cmd.exe`, or double-click it:

```bat
run_local_windows.bat
```

or `src\FinHive\run_windows.bat`. Both start the same app. Add `demo` to use the
synthetic demo ledger, or `demo-reset` to make the demo ledger new again. Close FinHive before
`demo-reset`. The accounts stay.

FinHive starts in a minimised window titled **FinHive Web - close to stop**, and the browser
opens at http://127.0.0.1:8765/ . Close that window to stop FinHive. Only this PC can reach it.

A checkout needs the web app built once, with Node 22: `cd web`, `npm ci`, `npm run build`.
A release zip already has it.

### First start: make the owner's account

The first time, the browser shows **Create the owner's account**. Type your email and a
password of at least 12 characters, two times, then click **Continue**. No command is needed.
The screen appears only when no account exists, and only on this computer.

To add a bookkeeper or a viewer, open **Account settings**, then click **Add a member**. FinHive
shows a temporary password once. They change it when they first sign in.

There is also an account command, for a PC where nobody can sign in as the owner. Close FinHive,
then run it from `src\FinHive`. It refuses while FinHive is open.

```bat
.venv\Scripts\python.exe -m finhive_app.infrastructure.auth.seed
```

It skips the owner when the ledger has one. It asks for each password; nothing is shown while
you type. For the demo ledger, set `FINHIVE_DB_PATH` to the demo database first.

What the launcher does, in order. Each step checks its result. On a failure it stops,
names the step, and keeps the window open.

1. Warns if the folder path is longer than 150 characters. Windows stops at 260, and
   Python packages nest deeply. Keep the repository in a short path such as `C:\FinHive`.
2. Finds Python 3.11 to 3.13. It tries `py -3.13`, `py -3.12`, `py -3.11`, then `py -3`
   and `python`, and uses the last two only if their version is in range. It rejects the
   Microsoft Store `python` stub and any version outside 3.11 to 3.13 (3.13 is recommended).
3. Reads a `.env` file next to the launcher, if there is one (see below).
4. Uses the existing `.venv`. If it does not run, the launcher deletes it and builds a new one.
5. Installs `requirements.txt` and the `finhive` package. pip errors show in the window.
6. Checks that `sqlalchemy`, `cryptography` and `uvicorn` import. If they do not, it
   rebuilds `.venv` once, then stops.
7. Starts FinHive and opens the browser.

Every step is written to `src\FinHive\data\logs\launcher.log`. The log holds no
secrets. If the app does not start, send that file.

### The `.env` file

Put `KEY=VALUE` lines in `src\FinHive\.env`. Lines that start with `#` are skipped.
Example:

```
OPENROUTER_API_KEY=your-key-here
```

- `OPENROUTER_API_KEY` switches on Ask FinHive. In FinHive Web the owner can save it in **Account
  settings** instead: it is encrypted there, and it wins over this file. Make a key at https://openrouter.ai/keys, add this
  line, then close FinHive and start it again. Each question costs a little money.
- Git ignores `.env`. Never commit it.
- A variable that is already set in your environment wins over the file.
- The launcher never prints or logs the values. You do not need `setx`.

### Check a new machine without opening FinHive

```bat
run_windows.bat --smoke
```

This builds `.venv`, installs the packages, then starts FinHive against a
throwaway data folder, on a free port, and stops it again. It exits 0 if the app starts. It never reads or writes your real
`data\` folder, your real ledger or your real key. The `desktop-nightly` GitHub workflow
runs this on a clean Windows machine every night.

### Update from a version in the `Loan Manager` folder

The folder `src\Loan Manager` is now `src\FinHive`, and the ledger `loans.db` is now
`finhive.db`. Your data moves by itself, once:

1. Close the older FinHive.
2. Put the new version over the old one, in the same folder. Do not delete `src\Loan Manager`.
3. Run `src\FinHive\run_windows.bat`. It says "Your data from the older version was brought along."

The ledger, key, accounts, backups and `.env` move. FinHive deletes and overwrites nothing. If both
folders hold data, it stops and changes nothing.

If the new version is in another folder, copy the whole old `data` folder into `src\FinHive` first.
After the move, an older version starts empty: the data is in the new folder. Make a new shortcut to
the new `run_windows.bat`.

### If the app says there is no key for a ledger

You copied `finhive.db` without its key file. If the old machine still has
`data\encryption\master_key.key`, copy it to the same place on this one. If the owner gave the key
a place, the file is in that folder: restore it here from the key backup and its 6 words
(`docs/KEY_MANAGEMENT.md`). Do not delete the key and let the app make a new one: a new key
cannot read old data.

### If the app says the ledger must be encrypted or migrated

The app prints numbered steps. On Windows they use `copy` and `cd /d`. Follow them in
`cmd.exe`.

### Launcher problems

- **No usable Python.** Install Python 3.13 from https://www.python.org/downloads/. Tick
  "py launcher" and "Add python.exe to PATH". If `python` opens the Microsoft Store, turn off
  its alias in Settings, Apps, Advanced app settings, App execution aliases.
- **A pip install fails with a long path error.** Move the repository to a shorter path, or
  turn on Windows long paths.
- **The launcher stops at some step.** Open `data\logs\launcher.log`. The last line names it.

The rest of this page covers the paused MVP2 web app only.

## MVP2 web app (paused)

One command brings up the FinHive web app locally: backend, frontend, and a
local database.

> **Without `--web` this script starts FinHive (the FinHive)**, as described at the top of this page. The rest of this page covers the paused MVP2 cloud prototype only.

## Prerequisites

- **Python 3.11 to 3.13** (3.13 recommended) — https://www.python.org/downloads/
- **Node.js 20+** — https://nodejs.org/
- **Supabase CLI** (optional but recommended) — https://supabase.com/docs/guides/cli.
  Provides local Postgres + Auth via `supabase start`. If you'd rather point at a
  hosted Supabase branch instead of running Postgres locally, skip this and set
  `DATABASE_URL` as described below.
- **A Docker API-compatible container runtime** (e.g. Docker Desktop) —
  required if you use the Supabase CLI path above; `supabase start` runs
  Postgres and Auth as containers and fails without a running runtime. The
  script checks for a running runtime before calling `supabase start` and
  fails with a readable error if none is found. Not needed if you set
  `DATABASE_URL` to point at a hosted Supabase branch instead.

## Run it

```bat
run_local_windows.bat --web
```

The script:

1. Checks the Python and Node versions and fails with a readable message if
   either is missing or too old.
2. Creates `.venv` (if it doesn't already exist) and installs backend
   dependencies with `pip install -e ".[dev]"`.
3. Installs frontend dependencies with `npm install` in `web\`.
4. Starts a local database: if `DATABASE_URL` is set (see below), it connects
   to that Supabase branch instead; otherwise it checks that a container
   runtime is running and then runs `supabase start` to spin up local
   Postgres + Auth.
5. Applies migrations, seeds the service account, and starts the API — once
   those exist (KCH-91, KCH-94, KCH-102 respectively). **Until all three
   exist, the script fails instead of launching a partial app**, since a
   clean-machine run without them is not a working local app. Pass
   `--web --allow-partial` (or set `ALLOW_PARTIAL_SETUP=1`) to opt into an
   SPA-only run anyway, e.g. for frontend-only work.
   Seeding (KCH-94) needs the service-account credentials described below,
   in addition to `DATABASE_URL`.
6. Starts the API on `http://localhost:8000` (in a separate console window)
   and the SPA on `http://localhost:5173`. The SPA dev server proxies `/api`
   requests to the API port (see `web\vite.config.ts`).

Close the API console window and press `Ctrl-C` in the main window to stop
the SPA dev server.

## Connecting to a Supabase branch instead of local Postgres

Add to `ops\.env.local` (gitignored — never commit credentials):

```bat
DATABASE_URL=postgresql://...supabase-branch-connection-string...
```

When `DATABASE_URL` is set, the script skips `supabase start` and uses that
connection directly.

## Service account credentials (KCH-94)

Milestone one skips public signup: a single service account is seeded for
the existing MVP1 user, with `role=owner` and a real `org_id`, authenticating
against Supabase Auth. Add its credentials to `ops\.env.local` alongside
`DATABASE_URL`:

```bat
SUPABASE_URL=http://127.0.0.1:54321
SUPABASE_SERVICE_ROLE_KEY=...
MVP1_OWNER_EMAIL=owner@example.com
MVP1_OWNER_PASSWORD=...
```

`SUPABASE_URL` defaults to `supabase start`'s local address if unset.
`SUPABASE_SERVICE_ROLE_KEY` bypasses Row Level Security and is used in
exactly one place, `finhive/db/admin.py`, to provision the Supabase Auth user
this seed needs. Re-running `python -m finhive.db.seed_service_account` (or
`run_local_windows.bat --web`) is idempotent: it looks the org and auth user up by
name/email before creating either.

## Current milestone state

M1a is being built incrementally. The script's migration and API steps
depend on infrastructure that hasn't landed yet:

| Step | Lands in |
|---|---|
| Migration runner | KCH-91 |
| Service account seed | KCH-94 — done |
| FastAPI app (`finhive.dev_server:app`) | KCH-102 |

Until all three exist, `run_local_windows.bat --web` fails with a list of what's
missing rather than launching an incomplete app — that partial state isn't
KCH-90's "working local app" acceptance criterion. Pass `--web --allow-partial`
(or set `ALLOW_PARTIAL_SETUP=1`) if you specifically want the SPA-only
subset anyway, e.g. for frontend-only work; the script prints a `PARTIAL
SETUP` warning naming what's missing rather than presenting it as success.
Once those land, re-running `run_local_windows.bat --web` (no other flag needed) picks
them up automatically.

## Troubleshooting

- **`ERROR: Python 3.11 to 3.13 is required`** — install Python 3.13 (3.11 and
  3.12 also work; 3.10 and 3.14 do not) and make sure it's on `PATH` (`python --version`).
- **`ERROR: Node.js 20 or higher is required`** — install Node 20+
  (`node --version` to check).
- **`no DATABASE_URL is set and the Supabase CLI was not found`** — install
  the Supabase CLI, or set `DATABASE_URL` in `ops\.env.local`.
- **`the Supabase CLI needs a running Docker-compatible container runtime`**
  — start Docker Desktop (or another Docker API-compatible runtime) and
  retry, or set `DATABASE_URL` in `ops\.env.local` instead.
- **`KCH-90 is not fully satisfiable yet`** — the migration runner,
  service-account seed, or API haven't landed. Pass `--web --allow-partial` for an
  SPA-only run, or wait for KCH-91/KCH-94/KCH-102.
- **Port already in use** — another process is bound to `8000` or `5173`;
  stop it or edit the port in `run_local_windows.bat` / `web\vite.config.ts`.
- **Script won't run / execution policy errors** — `run_local_windows.bat` is
  a batch file, not a PowerShell script; run it from `cmd.exe` (or
  double-click it in Explorer), not `powershell.exe -File`.
