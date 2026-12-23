"""FinHive Web (`loan_manager.web_service`) on a throwaway data folder, for `key.spec.ts`.

Unlike `serve.py` it runs the real service, so the key's set-up step and the locked start are
there (lane KEY, Q212 to Q214). The first run makes an owner account and writes its password to
`--credentials`; a later run on the same `--data` folder reuses the ledger, as a restart does.

    python e2e/serve_key.py --port 8801 --data /tmp/x/data --credentials /tmp/x/owner.json
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
APP = REPO / "src" / "Loan Manager"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--data", required=True)
    parser.add_argument("--credentials", required=True)
    args = parser.parse_args()

    data = Path(args.data)
    fresh = not data.exists()
    data.mkdir(parents=True, exist_ok=True)
    # Before `loan_manager.config` is imported: it reads these once, at import. The key comes
    # from this folder alone, whatever the shell has set.
    for name in [n for n in os.environ if n.startswith("FINHIVE_")]:
        if not name.startswith("FINHIVE_E2E"):
            del os.environ[name]
    os.environ["FINHIVE_DATA_DIR"] = str(data)
    os.environ["FINHIVE_DB_PATH"] = str(data / "loans.db")
    sys.path.insert(0, str(APP))

    if fresh:
        _make_owner(Path(args.credentials))

    from loan_manager import web_service

    return web_service.main([], port=args.port)


def _make_owner(credentials: Path) -> None:
    from loan_manager import config
    from loan_manager.application.interfaces.identity import Membership, Role
    from loan_manager.container import Container
    from loan_manager.infrastructure.database.session import DatabaseSession

    DatabaseSession.initialize(config.DB_PATH)
    container = Container()
    container.get_key_ring()
    container.upgrade_ledger()
    email, password = "owner@finhive.example", secrets.token_urlsafe(18)
    user_id = container.identity_provider().add_account(email, password)
    container.memberships().add(Membership(user_id, "org-1", "Demo Org", Role.OWNER, True))
    credentials.write_text(json.dumps({"email": email, "password": password}))
    container.shutdown()


if __name__ == "__main__":
    sys.exit(main())
