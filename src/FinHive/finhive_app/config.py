from __future__ import annotations

import os
import re
from collections.abc import Mapping
from pathlib import Path

BASE_DIR = Path(__file__).parent.parent
# FINHIVE_DATA_DIR points every data path (database, key file, logs) at another
# folder. The launcher self-check uses it so it never touches the real data.
_data_dir_override = os.environ.get("FINHIVE_DATA_DIR", "").strip()
DATA_DIR = (
    Path(_data_dir_override).expanduser().resolve() if _data_dir_override else BASE_DIR / "data"
)
DEFAULT_DB_PATH = DATA_DIR / "finhive.db"


def resolve_db_path(env: Mapping[str, str] | None = None) -> Path:
    """The SQLite file the app opens: `FINHIVE_DB_PATH` if set, else
    `DEFAULT_DB_PATH` (KCH-231 -- lets the demo seeder and manual testing
    point at a throwaway file without touching the live database).

    A blank, whitespace-only, or unset `FINHIVE_DB_PATH` falls back to
    `DEFAULT_DB_PATH` rather than resolving `""` (or `" "`) to the current
    directory. Any other value is
    `expanduser()`-ed and `resolve()`-ed to an absolute path, so it can be
    compared reliably (`==`, `os.path.samefile`) against `DEFAULT_DB_PATH`
    regardless of how it was spelled -- see
    `infrastructure/seed/demo_seed.py::assert_seed_target`, which depends on
    that to refuse seeding onto the live database.

    `env` is injectable so tests never touch the real environment; `None`
    (the default) reads `os.environ`, as `finhive.db.keys.load_key_ring`
    does for the same reason.
    """
    env = os.environ if env is None else env
    raw = env.get("FINHIVE_DB_PATH", "").strip()
    if not raw:
        return DEFAULT_DB_PATH
    return Path(raw).expanduser().resolve()


DB_PATH = resolve_db_path()
LOG_DIR = DATA_DIR / "logs"
LOG_FILE = LOG_DIR / "app.log"
RECOVERY_FILE = DATA_DIR / "approval_recovery.tmp"
BACKUP_DIR = DATA_DIR / "backups"
SETTINGS_FILE = DATA_DIR / "settings.json"
KEY_FILE = DATA_DIR / "encryption" / "master_key.key"
EXPORT_DIR = DATA_DIR / "exports"


def key_location_file() -> Path:
    """Where the chosen place of the master key is written (lane KEY, Q212): the store kind and
    the folder, never the key. A function, so that it follows `DATA_DIR`."""
    return DATA_DIR / "key_location.json"


def finhive_folder() -> Path:
    """The folder FinHive is installed in: the release or repository root when the app is under
    `src/`, else the app folder. The master key may not be kept inside it."""
    return BASE_DIR.parent.parent if BASE_DIR.parent.name == "src" else BASE_DIR

# Derived from DB_PATH, not DEFAULT_DB_PATH, so this stays consistent with
# whichever database FINHIVE_DB_PATH actually selected.
DATABASE_URL = f"sqlite:///{DB_PATH}"
LOG_MAX_BYTES = 5 * 1024 * 1024  # 5MB
LOG_BACKUP_COUNT = 3


# --- Hosted mode (lane H-FIX1; H1 threat model) --------------------------------------------
#
# One switch for the service that runs in the cloud behind a proxy. OFF by default: the desktop
# and FinHive Web on this PC never set it, so every default below is the one they have always
# had. The deployment (Cloud Run) sets these four. They are read here and nowhere else.
#
#   FINHIVE_HOSTED        "1" turns hosted mode on; anything else (or unset) is off.
#   FINHIVE_PROXY_KEY     the secret the Pages Function sends in `X-FinHive-Proxy-Key`.
#   FINHIVE_ALLOWED_HOSTS comma-separated Host names the hosted API answers to.
#   FINHIVE_GO_LIVE       "1" lets the hosted service start on a ledger that is not demo data.
#   FINHIVE_PURGE_AUDIENCE, FINHIVE_PURGE_CALLER  the service URL and the Cloud Scheduler service
#                         account's email that may call the hosted purge endpoint (T6).
HOSTED_ENV = "FINHIVE_HOSTED"
PROXY_KEY_ENV = "FINHIVE_PROXY_KEY"
ALLOWED_HOSTS_ENV = "FINHIVE_ALLOWED_HOSTS"
GO_LIVE_ENV = "FINHIVE_GO_LIVE"
PURGE_AUDIENCE_ENV = "FINHIVE_PURGE_AUDIENCE"
PURGE_CALLER_ENV = "FINHIVE_PURGE_CALLER"


def _flag(name: str, env: Mapping[str, str] | None) -> bool:
    env = os.environ if env is None else env
    return env.get(name, "").strip() == "1"


def hosted_mode(env: Mapping[str, str] | None = None) -> bool:
    """True only when `FINHIVE_HOSTED` is exactly "1". Off for the desktop and FinHive Web."""
    return _flag(HOSTED_ENV, env)


def go_live(env: Mapping[str, str] | None = None) -> bool:
    """True when hosted mode is on and `FINHIVE_GO_LIVE` is "1": the owner has said go (T12), and
    the hosted service may start on a ledger that is not demo data. Never true outside it."""
    return hosted_mode(env) and _flag(GO_LIVE_ENV, env)


def purge_settings(env: Mapping[str, str] | None = None) -> tuple[str | None, str | None]:
    """(audience, caller email) of the hosted purge endpoint (T6); each None when unset."""
    env = os.environ if env is None else env
    return (
        env.get(PURGE_AUDIENCE_ENV, "").strip() or None,
        env.get(PURGE_CALLER_ENV, "").strip() or None,
    )


def proxy_key(env: Mapping[str, str] | None = None) -> str | None:
    """The secret the Pages Function sends in `X-FinHive-Proxy-Key` (T3). None outside hosted
    mode, and None when no key is set: then no header names the client, whoever sends it."""
    env = os.environ if env is None else env
    if not hosted_mode(env):
        return None
    return env.get(PROXY_KEY_ENV, "").strip() or None


def hosted_allowed_hosts(env: Mapping[str, str] | None = None) -> frozenset[str] | None:
    """The Host names the hosted API answers to (T1): `FINHIVE_ALLOWED_HOSTS`, comma separated,
    lower case. None outside hosted mode (the loopback names apply, as always). In hosted mode an
    empty set means nothing is configured, and the caller refuses to start."""
    env = os.environ if env is None else env
    if not hosted_mode(env):
        return None
    names = (part.strip().lower() for part in env.get(ALLOWED_HOSTS_ENV, "").split(","))
    return frozenset(name for name in names if name)


# --- Public web origin behind the Pages Function (lane DEMO-CLOUD, H1 threat T2) ----------------
#
#   FINHIVE_PUBLIC_ORIGIN the origin the browser sees, e.g. https://finhive-demo.pages.dev. The API
#                         behind the Function sees plain http and the Cloud Run host, so the cookie
#                         mode's Origin check (`api/routers/auth.py`) and the cookie's Secure flag
#                         would be wrong without it. Hosted mode only; one https origin, no path.
PUBLIC_ORIGIN_ENV = "FINHIVE_PUBLIC_ORIGIN"


def public_origin(env: Mapping[str, str] | None = None) -> str | None:
    """The browser-facing origin (`https://host[:port]`, lower case), or None: not hosted mode,
    unset, or not exactly one https origin (a path, a query, another scheme: all refused)."""
    from urllib.parse import urlsplit

    env = os.environ if env is None else env
    if not hosted_mode(env):
        return None
    raw = env.get(PUBLIC_ORIGIN_ENV, "").strip().lower()
    try:
        parts = urlsplit(raw)
        host = parts.hostname
        port = parts.port
    except ValueError:
        return None
    if parts.scheme != "https" or not host or parts.path not in ("", "/"):
        return None
    if parts.query or parts.fragment or parts.username or parts.password:
        return None
    return f"https://{host}" + (f":{port}" if port else "")


# Strictly `https://host`: no port, no path, no trailing slash, no query, no user, no other scheme.
_BARE_HTTPS_ORIGIN = re.compile(r"https://[a-z0-9]([a-z0-9.-]*[a-z0-9])?", re.IGNORECASE)


def public_origin_is_wrong(env: Mapping[str, str] | None = None) -> bool:
    """True when hosted mode has `FINHIVE_PUBLIC_ORIGIN` set (not blank) to anything but a bare
    `https://host`. `public_origin` drops such a value without a word and every cookie sign-in is
    then refused; start-up refuses it instead (lane HFIX-FU, democloud N3). Unset or blank: False
    (today's behaviour). Outside hosted mode: False."""
    env = os.environ if env is None else env
    if not hosted_mode(env):
        return False
    raw = env.get(PUBLIC_ORIGIN_ENV, "").strip()
    return bool(raw) and _BARE_HTTPS_ORIGIN.fullmatch(raw) is None


# --- Cost and abuse limits (lane HFIX2, T10) ---------------------------------------------------
#
# FINHIVE_REQUEST_TIMEOUT_SECONDS  hosted mode only: the most seconds one request may run before
#                       the API answers 504 and ends it. Unset, blank, not a number, zero,
#                       negative or above 900: the default. Cloud Run's own `--timeout` is set
#                       above this, so the API's answer comes first.
REQUEST_TIMEOUT_ENV = "FINHIVE_REQUEST_TIMEOUT_SECONDS"
DEFAULT_REQUEST_TIMEOUT_SECONDS = 120.0
MAX_REQUEST_TIMEOUT_SECONDS = 900.0


def request_timeout_seconds(env: Mapping[str, str] | None = None) -> float | None:
    """The per-request time limit in hosted mode, else None (the desktop and FinHive Web have
    none). A setting that is not a finite number in (0, 900] is ignored: the default holds."""
    env = os.environ if env is None else env
    if not hosted_mode(env):
        return None
    try:
        seconds = float(env.get(REQUEST_TIMEOUT_ENV, "").strip())
    except ValueError:
        return DEFAULT_REQUEST_TIMEOUT_SECONDS
    if not 0 < seconds <= MAX_REQUEST_TIMEOUT_SECONDS:  # also False for nan
        return DEFAULT_REQUEST_TIMEOUT_SECONDS
    return seconds


# The 504 above ends only the ANSWER. A sync route runs on a worker thread that cancellation
# cannot stop, so the work behind it goes on, commits and spends until it ends by itself
# (C2 review S2). These bound the work itself, each below the request limit R, so a turn or a
# query ends on its own before the 504 (hosted mode only; None elsewhere):
#   - one model call may take at most R/3 (the LLM client's `timeout_s`),
#   - one agent turn stops starting new steps after R/2 (so R/2 + R/3 < R at the worst),
#   - one database statement may run at most 0.9 R (`statement_timeout`).
MODEL_CALL_SHARE = 1 / 3
AGENT_TURN_SHARE = 1 / 2
STATEMENT_SHARE = 0.9


def _share_of_request_timeout(share: float, env: Mapping[str, str] | None) -> float | None:
    limit = request_timeout_seconds(env)
    return None if limit is None else limit * share


def model_call_timeout_cap_seconds(env: Mapping[str, str] | None = None) -> float | None:
    """The longest one model call may take in hosted mode, else None."""
    return _share_of_request_timeout(MODEL_CALL_SHARE, env)


def agent_turn_budget_seconds(env: Mapping[str, str] | None = None) -> float | None:
    """The wall-clock time after which an agent turn starts no further step, else None."""
    return _share_of_request_timeout(AGENT_TURN_SHARE, env)


def statement_timeout_ms(env: Mapping[str, str] | None = None) -> int | None:
    """The Postgres `statement_timeout` for the ledger's connections in hosted mode, else None."""
    seconds = _share_of_request_timeout(STATEMENT_SHARE, env)
    return None if seconds is None else max(1, int(seconds * 1000))


# --- The database setting (lane PG) ---------------------------------------------------------
#
# FINHIVE_DATABASE_URL  a Postgres URL (`postgresql://user:password@host:port/name`) for the
#                       hosted service. Unset or blank: the SQLite file above, exactly as today.
#                       Read here and nowhere else; parsed and checked in
#                       `infrastructure/database/database_url.py`. Never log it: it has a password.
DATABASE_URL_ENV = "FINHIVE_DATABASE_URL"


def database_url_setting(env: Mapping[str, str] | None = None) -> str | None:
    """The raw `FINHIVE_DATABASE_URL`, or None when it is unset or blank."""
    env = os.environ if env is None else env
    return env.get(DATABASE_URL_ENV, "").strip() or None


# FINHIVE_DATABASE_CA_FILE  the absolute path of the PEM file holding the CA certificate that signed
#                       the database server's certificate (Supabase: Project Settings, Database,
#                       SSL Configuration). A database on another machine is reached with
#                       `sslmode=verify-full`, which checks the server against this file. It is a
#                       public certificate, so the path is plain configuration, not a secret; on
#                       Cloud Run it is a Secret Manager secret mounted as a file. Unused for a
#                       loopback or socket database and for SQLite. Checked in `database_url.py`.
DATABASE_CA_FILE_ENV = "FINHIVE_DATABASE_CA_FILE"


def database_ca_file_setting(env: Mapping[str, str] | None = None) -> str | None:
    """The raw `FINHIVE_DATABASE_CA_FILE`, or None when it is unset or blank."""
    env = os.environ if env is None else env
    return env.get(DATABASE_CA_FILE_ENV, "").strip() or None


# --- Hosted sign-in from the environment (lane AUTHENV, H-Q5) ------------------------------------
#
# The hosted container has no `data/settings.json`, so the sign-in provider is chosen here. Read in
# `infrastructure/auth/settings.py` and checked at start-up (`api/lifecycle.py`).
#
# FINHIVE_AUTH_PROVIDER "supabase" (the pilot) or "local". Hosted mode only, and not in the
#                       throwaway demo (`FINHIVE_DEMO_EPHEMERAL`), which keeps its local accounts.
#                       Unset or blank: `auth.provider` of settings.json, as on the desktop.
# SUPABASE_URL          the project URL, https://<project>.supabase.co (not a secret).
# SUPABASE_ANON_KEY     the project's anon (public) key. From the environment only.
# SUPABASE_SECRET_KEY   optional: the project's secret key (`sb_secret_...`, or the old
#                       `service_role` key), for "Add a member" and "Reset password" (Q230). It
#                       opens every account: from Secret Manager only; never logged. Unset: those
#                       two answer 409 `team_key_missing` and all else works.
AUTH_PROVIDER_ENV = "FINHIVE_AUTH_PROVIDER"
SUPABASE_URL_ENV = "SUPABASE_URL"
SUPABASE_ANON_KEY_ENV = "SUPABASE_ANON_KEY"  # noqa: S105 - the NAME of a setting, not a secret
SUPABASE_SECRET_KEY_ENV = "SUPABASE_SECRET_KEY"  # noqa: S105 - the NAME of a setting
DEMO_EPHEMERAL_ENV = "FINHIVE_DEMO_EPHEMERAL"  # also named in api/demo_ephemeral.py (test pins)


def hosted_auth_provider(env: Mapping[str, str] | None = None) -> str | None:
    """The provider name `FINHIVE_AUTH_PROVIDER` asks for (lower case), or None when the
    environment does not choose: outside hosted mode, in the throwaway demo, or when unset."""
    env = os.environ if env is None else env
    if not hosted_mode(env) or _flag(DEMO_EPHEMERAL_ENV, env):
        return None
    return env.get(AUTH_PROVIDER_ENV, "").strip().lower() or None


# --- Ask FinHive on the web (lane ASK-WEB, Q197) -----------------------------------------------
#
# FINHIVE_ASK_ENABLED   "1" turns the web's Ask FinHive on in HOSTED mode. Unset or anything else:
#                       the hosted service answers `503 ask_not_set_up` and spends no model
#                       credit. It is off by default there on purpose, and the throwaway demo
#                       (`FINHIVE_DEMO_EPHEMERAL`) stays off until the owner sets it: a question
#                       spends OpenRouter credit. Outside hosted mode (FinHive Web on this PC) it
#                       is always on: the model key (`OPENROUTER_API_KEY`) is the only switch.
# FINHIVE_ASK_DAILY_CALL_CAP  the most model calls a day (IST), Q21, for the web's Ask FinHive; it
#                       replaces `llm.daily_call_cap` of `data/settings.json` (the hosted service
#                       has no such file: the default is 50). Not a whole number from 1 to 1000:
#                       ignored.
# FINHIVE_ASK_PERSON_DAILY_CALL_CAP  the most model calls ONE signed-in person may use a day (IST)
#                       in the hosted service (Q204, C3 N5): one person cannot use up the day's
#                       total for the others. Default 20, inside the deployment's total above
#                       (default 50), which still caps everyone together. Counted in the server
#                       ledger (`spend_ledger.asked_by`), so a restart does not reset it. Not a
#                       whole number from 1 to 1000: the default. Ignored outside hosted mode.
ASK_ENABLED_ENV = "FINHIVE_ASK_ENABLED"
ASK_DAILY_CALL_CAP_ENV = "FINHIVE_ASK_DAILY_CALL_CAP"
ASK_DAILY_CALL_CAP_MAX = 1000
ASK_PERSON_DAILY_CALL_CAP_ENV = "FINHIVE_ASK_PERSON_DAILY_CALL_CAP"
ASK_PERSON_DAILY_CALL_CAP_DEFAULT = 20


def ask_enabled(env: Mapping[str, str] | None = None) -> bool:
    """True when the web's Ask FinHive may run: always outside hosted mode, and in hosted mode
    only when `FINHIVE_ASK_ENABLED` is exactly "1"."""
    return not hosted_mode(env) or _flag(ASK_ENABLED_ENV, env)


def ask_daily_call_cap(env: Mapping[str, str] | None = None) -> int | None:
    """The daily model-call cap from `FINHIVE_ASK_DAILY_CALL_CAP`, or None (use the default).
    A value that is not a whole number from 1 to 1000 is ignored, never half-read."""
    env = os.environ if env is None else env
    raw = env.get(ASK_DAILY_CALL_CAP_ENV, "").strip()
    if not raw.isascii() or not raw.isdigit():
        return None
    value = int(raw)
    return value if 1 <= value <= ASK_DAILY_CALL_CAP_MAX else None


def ask_person_daily_call_cap(env: Mapping[str, str] | None = None) -> int | None:
    """The most model calls one person may use a day (IST) in hosted mode (Q204): the setting, or
    20 when it is unset or not a whole number from 1 to 1000. None outside hosted mode (the
    desktop and FinHive Web on a PC have one person and keep only the total)."""
    env = os.environ if env is None else env
    if not hosted_mode(env):
        return None
    raw = env.get(ASK_PERSON_DAILY_CALL_CAP_ENV, "").strip()
    if raw.isascii() and raw.isdigit() and 1 <= int(raw) <= ASK_DAILY_CALL_CAP_MAX:
        return int(raw)
    return ASK_PERSON_DAILY_CALL_CAP_DEFAULT


# --- Key rotation reminders by email (lane KEYDUE, Q199) --------------------------------------
#
# The hosted key is rotated once a year (H-Q31). The daily Cloud Scheduler call sends a reminder
# by Gmail SMTP at 30, 7 and 2 days before the due date and once when it is overdue.
#
#   FINHIVE_SMTP_FROM      the Gmail address the reminders are sent from (and log in as).
#   FINHIVE_SMTP_PASSWORD  that account's app password. From Secret Manager only; never logged.
#                          Unset: no email is sent (the banner in the web still shows).
SMTP_FROM_ENV = "FINHIVE_SMTP_FROM"
SMTP_PASSWORD_ENV = "FINHIVE_SMTP_PASSWORD"  # noqa: S105 - the variable's name, not a password
SMTP_HOST = "smtp.gmail.com"
SMTP_PORT = 587  # STARTTLS


def smtp_settings(env: Mapping[str, str] | None = None) -> tuple[str, str] | None:
    """(from address, app password) for the reminder email, or None when either is unset or the
    service is not hosted. Never logged."""
    env = os.environ if env is None else env
    if not hosted_mode(env):
        return None
    sender = env.get(SMTP_FROM_ENV, "").strip()
    password = env.get(SMTP_PASSWORD_ENV, "")
    if not sender or not password.strip():
        return None
    return sender, password
