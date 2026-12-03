#!/bin/bash
set -e

echo "=== Loan Manager — macOS Launcher ==="

# Python version check
PYTHON_CMD=""
# Python 3.13+ recommended; 3.10 minimum
for cmd in python3.14 python3.13 python3.12 python3.11 python3.10 python3; do
    if command -v "$cmd" &>/dev/null; then
        VERSION=$("$cmd" -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')")
        MAJOR=$(echo "$VERSION" | cut -d. -f1)
        MINOR=$(echo "$VERSION" | cut -d. -f2)
        if [ "$MAJOR" -ge 3 ] && [ "$MINOR" -ge 10 ]; then
            PYTHON_CMD="$cmd"
            break
        fi
    fi
done

if [ -z "$PYTHON_CMD" ]; then
    echo "ERROR: Python 3.10 or higher is required but was not found."
    echo "Please install Python 3.10+ from https://www.python.org/downloads/"
    exit 1
fi

echo "Using: $($PYTHON_CMD --version)"

# Setup virtual environment
# Resolved from this script's own location so every path below is independent of
# where the user invoked it from. `cd -P` follows symlinks to a real directory.
APP_DIR="$(cd -P "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd -P "$APP_DIR/../.." && pwd)"

VENV_DIR="$APP_DIR/.venv"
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
