"""The server the Playwright smokes run against (lane 4b-1, Q97).

One throwaway ledger in a temp folder (never `data/loans.db`): the demo loans, and three accounts,
one per role. It serves the SAME app the desktop serves (`EmbeddedApi`: the API, `web/dist`, the
Host guard, the Content-Security-Policy), on a port of its own. The passwords are made up for this
run and written to `--credentials`, a file the specs read; nothing is kept in the repository.

One limit differs, in this process only: the body requests a minute per address (the app: 120, in
`api/middleware.py`). The specs act as three people from one address at machine speed, so on the
app's limit a spec failed with 429 on the volume of the specs before it (run 20261216-103107, lane
rule 21). The sign-in throttle (5 wrong passwords) and every other limit are the app's own.

    python e2e/serve.py --port 8791 --credentials /tmp/finhive-e2e-credentials.json
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import shutil
import signal
import sys
import tempfile
import threading
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
APP = REPO / "src" / "Loan Manager"
ROLES = ("owner", "bookkeeper", "viewer")
E2E_BODY_REQUESTS_PER_MINUTE = 1200


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8791)
    parser.add_argument("--credentials", required=True)
    parser.add_argument(
        "--max-seconds", type=int, default=0, help="stop by itself after this long (0: no limit)"
    )
    args = parser.parse_args()

    data = Path(tempfile.mkdtemp(prefix="finhive-e2e-"))
    # Before `loan_manager.config` is imported: it reads these once, at import.
    os.environ["FINHIVE_DATA_DIR"] = str(data)
    os.environ["FINHIVE_DB_PATH"] = str(data / "loans.db")
    sys.path.insert(0, str(APP))

    from loan_manager.infrastructure import single_instance

    # Q160: the desktop and FinHive Web claim this process's slot before the key or the ledger,
    # and so does this server, in its own temp folder. A process with no slot cannot see another
    # FinHive, so "Rotate now" refuses it (409 another_finhive_open, review N1).
    single_instance.claim_for_process(data)
    try:
        return _serve(args)
    finally:
        single_instance.release_for_process()
        shutil.rmtree(data, ignore_errors=True)
        Path(args.credentials).unlink(missing_ok=True)


def _serve(args: argparse.Namespace) -> int:
    from loan_manager import config
    from loan_manager.application.interfaces.identity import Membership, Role
    from loan_manager.container import Container
    from loan_manager.embedded_api import EmbeddedApi
    from loan_manager.infrastructure.database.session import DatabaseSession
    from loan_manager.infrastructure.seed.demo_fixture import FIXTURE_TODAY
    from loan_manager.infrastructure.seed.demo_seed import seed
    from loan_manager.main import recompute_statuses

    DatabaseSession.initialize(config.DB_PATH)
    container = Container()
    container.get_key_ring()
    container.upgrade_ledger()
    seed(DatabaseSession.get_session, today=FIXTURE_TODAY)
    container.start_metrics()
    recompute_statuses(container)

    provider = container.identity_provider()
    credentials = {}
    for role in ROLES:
        email = f"{role}@finhive.example"
        password = secrets.token_urlsafe(18)
        user_id = provider.add_account(email, password)
        container.memberships().add(Membership(user_id, "org-1", "Demo Org", Role(role), True))
        credentials[role] = {"email": email, "password": password}
    Path(args.credentials).write_text(json.dumps(credentials))

    from loan_manager.api import middleware

    app_limit = middleware.MAX_BODY_REQUESTS
    middleware.MAX_BODY_REQUESTS = E2E_BODY_REQUESTS_PER_MINUTE
    print(
        f"e2e server: {E2E_BODY_REQUESTS_PER_MINUTE} body requests a minute per address "
        f"(the app: {app_limit})",
        flush=True,
    )
    api = EmbeddedApi(container, port=args.port)
    outcome = api.start()
    if outcome != "started" or not api.wait_started():
        print(f"e2e server did not start: {outcome}", file=sys.stderr)
        container.shutdown()
        return 1

    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    stop.wait(args.max_seconds or None)
    api.stop()
    container.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
