#!/bin/bash
set -e

echo "=== Loan Manager — macOS Launcher ==="

# Python version check. One supported range, 3.11 to 3.13 (decisions Q24, Q25): CI tests
# those three, and the Postgres tooling has no 3.14 wheel. 3.13 is preferred. A bare
# `python3` is used only if its version is in range; an older or newer one is never picked.
PYTHON_CMD=""
SAW_OUT_OF_RANGE=""
for cmd in python3.13 python3.12 python3.11 python3; do
    if command -v "$cmd" &>/dev/null; then
        VERSION=$("$cmd" -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')" 2>/dev/null) || continue
        MAJOR=$(echo "$VERSION" | cut -d. -f1)
        MINOR=$(echo "$VERSION" | cut -d. -f2)
        if [ "$MAJOR" = "3" ] && [ "$MINOR" -ge 11 ] && [ "$MINOR" -le 13 ]; then
            PYTHON_CMD="$cmd"
            break
        fi
        SAW_OUT_OF_RANGE="$VERSION"
    fi
done

if [ -z "$PYTHON_CMD" ]; then
    echo "ERROR: Python 3.11 to 3.13 is required, and no usable one was found."
    if [ -n "$SAW_OUT_OF_RANGE" ]; then
        echo "       Python $SAW_OUT_OF_RANGE is installed, but it is outside the supported range."
    fi
    echo "Please install Python 3.13 (recommended) from https://www.python.org/downloads/"
    exit 1
fi

echo "Using: $($PYTHON_CMD --version)"

# Setup virtual environment
# Resolved from this script's own location so every path below is independent of
# where the user invoked it from. `cd -P` follows symlinks to a real directory.
APP_DIR="$(cd -P "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd -P "$APP_DIR/../.." && pwd)"

VENV_DIR="$APP_DIR/.venv"
# A venv made by an earlier launcher may hold a Python outside 3.11 to 3.13 (the old Mac
# launcher preferred 3.14): recreate it rather than install into it.
if [ -d "$VENV_DIR" ] && ! "$VENV_DIR/bin/python" -c "import sys; sys.exit(0 if (3, 11) <= sys.version_info[:2] <= (3, 13) else 1)" &>/dev/null; then
    echo "The existing .venv does not hold Python 3.11 to 3.13. Recreating it."
    rm -rf "$VENV_DIR"
fi
if [ ! -d "$VENV_DIR" ]; then
    echo "Creating virtual environment..."
    "$PYTHON_CMD" -m venv "$VENV_DIR"
fi

# Activate venv
source "$VENV_DIR/bin/activate"

# Install/upgrade requirements
echo "Installing requirements..."
pip install --quiet --upgrade pip
pip install --quiet -r "$APP_DIR/requirements.txt"

# The finhive package supplies encryption at rest (ARB D-15). Installed from a
# path derived from THIS SCRIPT's location, never a relative path in
# requirements.txt — pip resolves those against its own working directory, so
# `-e ../..` installs whatever happens to sit two levels above the caller.
pip install --quiet -e "$REPO_ROOT"

# Encryption master key. Sourced here because the app reads os.environ and has no
# dotenv dependency; without this, ops/.env.local is a file nothing loads.
if [ -f "$REPO_ROOT/ops/.env.local" ]; then
    set -a
    # shellcheck disable=SC1091
    . "$REPO_ROOT/ops/.env.local"
    set +a
fi

# .env next to this launcher (decision Q23), loaded the way run_windows.bat loads it:
# KEY=VALUE per line; blank lines and lines starting with # are skipped; a variable that
# is already set wins; values are never printed. The file is READ, line by line, never
# sourced or eval'd, so `$(...)`, backticks and `;` in a value are plain text.
# Like the Windows launcher, a value is taken as written (quotes are not stripped).
ENV_FILE="$APP_DIR/.env"
ENV_N=0
ENV_SKIPPED=0
if [ -f "$ENV_FILE" ]; then
    while IFS= read -r ENV_LINE || [ -n "$ENV_LINE" ]; do
        ENV_LINE="${ENV_LINE%$'\r'}"                              # CRLF line ending
        ENV_LINE="${ENV_LINE#"${ENV_LINE%%[![:space:]]*}"}"       # leading blanks
        case "$ENV_LINE" in
            ""|"#"*) continue ;;
        esac
        ENV_KEY="${ENV_LINE%%=*}"
        ENV_KEY="${ENV_KEY%"${ENV_KEY##*[![:space:]]}"}"          # trailing blanks
        if [ "$ENV_KEY" = "$ENV_LINE" ] || ! [[ "$ENV_KEY" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]]; then
            ENV_SKIPPED=$((ENV_SKIPPED + 1))                       # not KEY=VALUE: counted, never shown
            continue
        fi
        if [ -z "${!ENV_KEY:-}" ]; then
            export "$ENV_KEY=${ENV_LINE#*=}"
            ENV_N=$((ENV_N + 1))
        fi
    done < "$ENV_FILE"
    if [ "$ENV_N" -gt 0 ]; then
        echo "Loaded $ENV_N setting(s) from .env"
    else
        echo "Note: .env found, but it set no new variables."
    fi
    if [ "$ENV_SKIPPED" -gt 0 ]; then
        echo "Note: $ENV_SKIPPED line(s) in .env are not KEY=VALUE and were skipped."
    fi
fi
unset ENV_FILE ENV_LINE ENV_KEY ENV_SKIPPED
# --smoke: run the offscreen self-check against a throwaway data folder (it never
# touches the real data folder or key) and stop. Used by the desktop-nightly job.
if [ "${1:-}" = "--smoke" ]; then
    cd "$APP_DIR"
    echo "Running the self-check (offscreen, throwaway data folder)..."
    exec env QT_QPA_PLATFORM=offscreen python -m loan_manager.selfcheck
fi
# No key in the environment: the app creates data/encryption/master_key.key on
# first launch and reuses it after that (F-006).
if [ -z "${FINHIVE_KEY_VERSION:-}" ]; then
    echo "Encryption key file: $APP_DIR/data/encryption/master_key.key"
    echo "  Created on first launch if missing. Back it up - without it your data cannot be read."
fi

# Run the application
cd "$APP_DIR"

# --api (decision Q9): serve the HTTP API on this machine instead of opening the desktop.
# It binds the loopback address 127.0.0.1 only, never every interface. Combine it with `demo` / `demo-reset` to serve the
# demo ledger. The default launch (no --api) is unchanged.
API_MODE=0
for arg in "$@"; do
    if [ "$arg" = "--api" ]; then
        API_MODE=1
    fi
done

# Demo ledger (MVP1.1): `./run_mac.sh demo` seeds a synthetic 27-loan ledger
# outside data/ on first use and launches on it; `demo-reset` reseeds it. Uses
# this launcher's venv python, so nothing needs activating by hand and
# `python` vs `python3` never matters (F-003). Override the location with
# FINHIVE_DEMO_DB. Without an argument the app opens your real ledger.
MODE="${1:-}"
if [ "$MODE" = "--api" ]; then
    MODE="${2:-}"  # `--api demo` serves the demo ledger
fi
if [ "$MODE" = "demo" ] || [ "$MODE" = "demo-reset" ]; then
    DEMO_DB="${FINHIVE_DEMO_DB:-$HOME/finhive-demo/demo.db}"
    mkdir -p "$(dirname "$DEMO_DB")"
    # Seed with FINHIVE_DB_PATH unset: the seeder refuses to overwrite the
    # database the app is currently pointed at.
    if [ "$MODE" = "demo-reset" ]; then
        env -u FINHIVE_DB_PATH python -m loan_manager.infrastructure.seed --db "$DEMO_DB" --replace
    elif [ ! -s "$DEMO_DB" ]; then
        env -u FINHIVE_DB_PATH python -m loan_manager.infrastructure.seed --db "$DEMO_DB"
    fi
    export FINHIVE_DB_PATH="$DEMO_DB"
    echo "Using the demo ledger: $FINHIVE_DB_PATH"
fi

if [ "$API_MODE" = "1" ]; then
    # --no-access-log: uvicorn's access log prints each URL with its query string, and a
    # query can carry a borrower name. Errors and start-up still log.
    echo "Starting the Loan Manager API on http://127.0.0.1:8765 (Ctrl+C to stop)..."
    exec python -m uvicorn loan_manager.api.app:app --host 127.0.0.1 --port 8765 --no-access-log
fi

echo "Starting Loan Manager..."
python -m loan_manager.main
