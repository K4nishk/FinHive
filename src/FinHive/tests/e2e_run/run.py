"""The automatic part of docs/testing/E2E_PLAYBOOK.md. It starts the real programs and uses them.

    python tests/e2e_run/run.py pc        FinHive on this PC, with its own ledger file
    python tests/e2e_run/run.py server    the web app, with a separate Postgres database
    python tests/e2e_run/run.py real      the same, in real-data mode (a stand-in for Supabase)

Run it from `src/FinHive`. All data is made up and lives in a temporary folder, on ports of its own.
`server` and `real` need FINHIVE_TEST_POSTGRES_URL: they make a database of their own and drop it.
Each check prints one line, PASS or FAIL. The exit code is 1 if any check fails. Not a pytest file.
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

APP = Path(__file__).resolve().parents[2]
REPO = APP.parents[1]
sys.path[:0] = [str(APP), str(REPO)]

PAN = "ABCPD1234E"
NAME = "zubin testwala"
OWNER, BOOK, VIEW = "owner@example.test", "book@example.test", "view@example.test"
WEB = "https://finhive-web.example.test"
HEAD = max(f.stem for f in (APP / "finhive_app").rglob("versions/0*.py"))
START_PC = (
    "import sys; from finhive_app import web_service as w; w.PORT = int(sys.argv[1]); "
    "sys.exit(w.main([]))"
)
# Real-data mode accepts only an https Supabase address. This start sends that one address to the
# stand-in on this computer. Nothing else of FinHive changes.
SUPABASE = "https://made-up-project.supabase.test"
START_REAL = f"""
import os, sys, httpx
here = httpx.URL(os.environ["E2E_STAND_IN"])
send = httpx.HTTPTransport.handle_request
def to_stand_in(self, request):
    if str(request.url).startswith("{SUPABASE}/"):
        request.url = request.url.copy_with(scheme="http", host=here.host, port=here.port)
    return send(self, request)
httpx.HTTPTransport.handle_request = to_stand_in
from finhive_app.hosted_service import main
sys.exit(main([]))
"""
SEED_ACCOUNTS = """
import sys
from finhive_app.container import Container
from finhive_app.infrastructure.auth.seed import seed
from finhive_app.infrastructure.database.session import DatabaseSession
DatabaseSession.initialize()
c = Container()
seed(c.identity_provider(), c.memberships(), lambda _p: sys.argv[1], out=lambda _t: None)
"""


class Run:
    """The checks of one track, and the programs and folders that it made."""

    def __init__(self, track: str, port: int) -> None:
        self.track, self.port, self.base = track, port, f"http://127.0.0.1:{port}"
        self.tmp = Path(tempfile.mkdtemp(prefix=f"finhive-e2e-{track}-"))
        self.failed: list[str] = []
        self.count = 0
        self.proc: subprocess.Popen | None = None
        self.headers = {"Origin": self.base}
        self.secrets: list[str] = [PAN, NAME]
        self.secrets_of: dict[str, str] = {}
        self.env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith(("FINHIVE_", "OPENROUTER", "SUPABASE", "SMTP"))
            and not k.lower().endswith("_proxy")  # a proxy would answer for the stand-in
        }
        self.env |= {
            "PYTHONPATH": os.pathsep.join([str(APP), str(REPO)]),
            "PYTHONDONTWRITEBYTECODE": "1",
            "FINHIVE_DATA_DIR": str(self.tmp / "data"),
        }

    def check(self, text: str, ok: object, saw: object = "") -> bool:
        self.count += 1
        number = f"{self.track.upper()}-{self.count:02d}"
        print(f"{'PASS' if ok else 'FAIL'}  {number}  {text}", flush=True)
        if not ok:
            self.failed.append(number)
            print(f"            saw: {str(saw)[:400]}", flush=True)
        return bool(ok)

    # ---- programs -----------------------------------------------------------------------------

    def settings(self, change: dict | None) -> dict[str, str]:
        """This run's environment with `change` on top. A value of None removes the setting."""
        return {k: v for k, v in (self.env | (change or {})).items() if v is not None}

    def tool(self, *args: str, env: dict | None = None) -> tuple[int, str]:
        done = subprocess.run(
            [sys.executable, *args],
            cwd=APP,
            env=self.settings(env),
            capture_output=True,
            text=True,
            timeout=120,
        )
        return done.returncode, done.stdout + done.stderr

    def command(self) -> list[str]:
        if self.track == "pc":
            return [sys.executable, "-c", START_PC, str(self.port)]
        if self.track == "real":
            return [sys.executable, "-c", START_REAL]
        return [sys.executable, "-m", "finhive_app.hosted_service"]

    def start(self, env: dict | None = None) -> str:
        """Start FinHive. "" when it answers, else what it printed before it stopped."""
        self.stop()
        out = self.tmp / "console.log"
        with out.open("ab") as log:
            before = log.tell()
            self.proc = subprocess.Popen(
                self.command(), cwd=APP, env=self.settings(env), stdout=log, stderr=log
            )
        until = time.monotonic() + 60
        while time.monotonic() < until and self.proc.poll() is None:
            with contextlib.suppress(OSError):
                if self.call("GET", "/api/admin/health")[0] in (200, 423):
                    return ""
            time.sleep(0.2)
        self.stop()
        return out.read_bytes()[before:].decode("utf-8", "replace") or "stopped with no message"

    def stop(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            self.proc.wait(30)
        self.proc = None

    def close(self) -> None:
        self.stop()
        if self.failed:
            print(f"The files of this run are kept in {self.tmp}")
        else:
            shutil.rmtree(self.tmp, ignore_errors=True)

    # ---- requests -----------------------------------------------------------------------------

    def call(self, method, path, body=None, token=None, headers=None, raw=None):
        data = raw if raw is not None else None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(self.base + path, method=method, data=data)
        sent = {"Content-Type": "application/json"} | self.headers | (headers or {})
        if token:
            sent["Authorization"] = f"Bearer {token}"
        for key, value in sent.items():
            request.add_header(key, value)
        try:
            with urllib.request.urlopen(request, timeout=60) as answer:
                code, got = answer.status, answer.read()
        except urllib.error.HTTPError as refused:
            code, got = refused.code, refused.read()
        try:
            return code, json.loads(got) if got else {}
        except ValueError:
            return code, {"text": got[:300].decode("utf-8", "replace")}

    def sign_in(self, email: str, password: str):
        return self.call("POST", "/api/auth/token", {"email": email, "password": password})

    def token(self, email: str, password: str) -> str:
        code, got = self.sign_in(email, password)
        if code != 200:
            raise RuntimeError(f"sign-in failed: {code} {got}")
        return got["access_token"]

    def upload(self, path: str, text: str, token: str):
        mark = "finhive-e2e-boundary"
        body = (
            f'--{mark}\r\nContent-Disposition: form-data; name="file"; filename="t.csv"\r\n'
            f"Content-Type: text/csv\r\n\r\n{text}\r\n--{mark}--\r\n"
        ).encode()
        kind = {"Content-Type": f"multipart/form-data; boundary={mark}"}
        return self.call("POST", path, token=token, raw=body, headers=kind)

    def items(self, path: str, token: str) -> list[dict]:
        code, got = self.call("GET", path, token=token)
        if code != 200:
            raise RuntimeError(f"{path}: {code} {got}")
        return got["items"]

    def decide(self, report: str, what: str, token: str):
        version = self.call("GET", f"/api/approvals/{report}", token=token)[1].get("row_version")
        match = {"If-Match": f'"v{version}"'}
        return self.call("POST", f"/api/approvals/{report}/{what}", {}, token, match)

    def last_checks(self, env: dict | None = None) -> None:
        """The sign-in lock goes last: it locks this computer's address for 15 minutes."""
        said = self.start(env)
        tries = [self.sign_in("guess@example.test", f"wrong-{n}")[0] for n in range(6)]
        self.check(
            "After 5 wrong passwords the sign-in is locked",
            not said and tries == [401] * 5 + [429],
            (said, tries),
        )
        text = "".join(
            f.read_text("utf-8", "replace") for f in self.tmp.rglob("*.log*") if f.is_file()
        ).lower()
        found = [n for n, s in enumerate(self.secrets) if s and s.lower() in text]
        self.check(
            "The logs hold no password, no PAN, no name and no key", text and not found, found
        )


def new_row(name: str, amount: int = 125000) -> dict:
    return {
        "borrower_name": name,
        "borrower_group": "Test Group",
        "depositor_name": "Ravi Depositor",
        "amount": amount,
        "giving_date": "2026-12-15",
        "due_period": 6,
    }


def ledger_checks(run: Run, owner: str, book: str, view: str) -> str:
    """The daily work, the same on a PC and on a server. Returns the deposit's reference."""
    code, sec = run.call("POST", "/api/securities", new_row(NAME), owner)
    code2, dep = run.call("POST", "/api/deposits", new_row(NAME), book)
    ref = dep.get("reference_id", "")
    run.check(
        "A security and a deposit are saved, each with its own reference",
        (code, code2) == (201, 201) and ref.startswith("D"),
        (sec, dep),
    )
    twins = run.call("GET", "/api/deposits/matches", token=owner)[1]
    run.check(
        "The two rows are marked as also in the other list",
        ref in twins["deposits"] and sec["reference_id"] in twins["securities"],
        twins,
    )
    codes = [
        run.call("POST", "/api/deposits", new_row("Not Allowed"), view)[0],
        run.call("GET", "/api/account/team", token=book)[0],
        run.call("GET", "/api/account/key", token=view)[0],
        run.call("GET", "/api/securities")[0],
    ]
    run.check(
        "A viewer cannot add, only the owner sees team and key",
        codes == [403, 403, 403, 401],
        codes,
    )

    ask = {"reference_ids": [ref], "extension_period": 3, "interest_rate": "12"}
    code, got = run.call("POST", "/api/deposits/extend", ask, book)
    report = got.get("report_id", "")
    due = run.call("GET", f"/api/deposits/{ref}", token=owner)[1]["due_date"]
    run.check(
        "An extension waits for approval and moves no date",
        (code, due) == (202, "2027-06-15"),
        (got, due),
    )
    again = run.call("POST", "/api/deposits/extend", ask, owner)
    run.check("A second extension is refused while one waits", again[0] == 409, again)
    code = run.decide(report, "approve", book)[0]
    run.check("A bookkeeper cannot approve", code == 403, code)
    code, got = run.decide(report, "approve", owner)
    due = run.call("GET", f"/api/deposits/{ref}", token=owner)[1]["due_date"]
    run.check(
        "The owner approves, and the date moves", (code, due) == (200, "2027-09-15"), (got, due)
    )
    code, got = run.decide(report, "revert", owner)
    due = run.call("GET", f"/api/deposits/{ref}", token=owner)[1]["due_date"]
    run.check("A revert brings the old date back", (code, due) == (200, "2027-06-15"), (got, due))

    version = run.call("GET", f"/api/deposits/{ref}", token=owner)[1]["row_version"]
    change = {"amount": 126000}
    first = run.call("PATCH", f"/api/deposits/{ref}", change, owner, {"If-Match": f'"v{version}"'})
    stale = run.call("PATCH", f"/api/deposits/{ref}", change, book, {"If-Match": f'"v{version}"'})
    run.check(
        "A change is saved, and a second change on the old version is refused",
        first[0] == 200 and (stale[0], stale[1].get("code")) == (409, "edit_conflict"),
        (first[0], stale),
    )

    # 126,000 for 3 months at 12% a year: 3,780 interest. 10% TDS: 378.
    sums = {
        "list_name": "deposits",
        "mode": "Monthly",
        "reference_ids": [ref],
        "extension_period": 3,
        "interest_rate": "12",
        "commission_rate": "0",
        "tds_flag": True,
    }
    code, got = run.call("POST", "/api/calculations", sums, owner)
    total = got.get("totals", {})
    figures = [float(total.get(k, 0)) for k in ("amount", "interest", "tds")]
    run.check(
        "The interest figures are right (3,780 and TDS 378)",
        code == 200 and figures == [126000, 3780, 378],
        (code, got),
    )
    version = run.call("GET", f"/api/deposits/{ref}", token=owner)[1]["row_version"]
    paid = {"paidoff_date": "2026-12-24", "interest_rate": "12"}
    code, got = run.call(
        "POST", f"/api/deposits/{ref}/paid-off", paid, book, {"If-Match": f'"v{version}"'}
    )
    done = run.decide(got.get("report_id", ""), "approve", owner)[0]
    gone = ref not in [d["reference_id"] for d in run.items("/api/deposits", owner)]
    undone = run.decide(got.get("report_id", ""), "revert", owner)[0]
    back = ref in [d["reference_id"] for d in run.items("/api/deposits", owner)]
    run.check(
        "A paid-off deposit leaves the list after approval, and a revert brings it back",
        (code, done, gone, undone, back) == (201, 200, True, 200, True),
        (code, got, done, gone, undone, back),
    )

    before = len(run.items("/api/deposits", owner))
    securities = len(run.items("/api/securities", owner))
    head = (
        "borrower_name,borrower_group,depositor_name,depositor_group,amount,giving_date,due_date\n"
    )
    rows = (
        "Import One,Test Group,Ravi Depositor,,100000,15/12/2026,15/06/2027\n"
        "Bad Row,Test Group,Nobody,,,16/12/2026,16/06/2027\n"
    )
    code, got = run.upload("/api/imports?target=deposits", head + rows, owner)
    preview = got.get("preview", {})
    unchanged = len(run.items("/api/deposits", owner)) == before
    run.check(
        "An import shows a preview first and saves nothing yet",
        code == 201
        and unchanged
        and (preview.get("total_new"), preview.get("total_invalid")) == (1, 1),
        got,
    )
    code, got = run.call("POST", f"/api/imports/{got.get('import_id')}/commit", token=owner)
    after = len(run.items("/api/deposits", owner)), len(run.items("/api/securities", owner))
    run.check(
        "The commit adds one deposit and no security",
        after == (before + 1, securities),
        (code, got, after),
    )

    code, got = run.call("PUT", "/api/people/pan", {"name": NAME, "pan": PAN}, owner)
    people = run.items("/api/people", owner)
    masked = PAN not in json.dumps(people)
    shown = run.call("POST", f"/api/people/{got.get('person_id')}/pan/reveal", {}, owner)
    clerk = run.call("POST", f"/api/people/{got.get('person_id')}/pan/reveal", {}, book)
    hidden = run.call("POST", f"/api/people/{got.get('person_id')}/pan/reveal", {}, view)
    run.check(
        "A PAN is hidden in the list, the owner and a bookkeeper can show it, a viewer cannot",
        code == 200
        and masked
        and all(PAN in json.dumps(answer[1]) for answer in (shown, clerk))
        and hidden[0] == 403,
        (code, got, masked, shown[0], clerk[0], hidden[0]),
    )

    setup = {
        "list_name": "deposits",
        "name": f"{NAME} quarterly",
        "mode": "Daily",
        "interest_rate": "12",
        "commission_rate": "0.15",
        "commission_per": "month",
        "period": 90,
        "unit": "days",
        "tds": True,
    }
    code, saved = run.call("POST", "/api/report-setups", setup, owner)
    again = run.call("POST", "/api/report-setups", setup, book)
    refused = run.call("POST", "/api/report-setups", {**setup, "name": "other"}, view)
    listed = [run.items("/api/report-setups", token) for token in (owner, book, view)]
    run.check(
        "A saved report setup is the same for everybody, a viewer cannot save one, and a name "
        "is used once",
        code == 201
        and all(items == [{**setup, "setup_id": saved["setup_id"]}] for items in listed)
        and (refused[0], again[0], again[1].get("code")) == (403, 409, "setup_exists"),
        (code, saved, again, refused[0], listed),
    )
    return ref


def password_checks(run: Run, owner_pw: str) -> str:
    """Password changes and the team. Returns the owner's new password."""
    first = run.token(OWNER, owner_pw)
    bad = run.call("POST", "/api/account/password", {"current_password": "not-my-password"}, first)
    run.check("A password change needs the current password", bad[0] == 400, bad)
    code, got = run.call("POST", "/api/account/password", {"current_password": owner_pw}, first)
    new = got.get("password", "")
    run.secrets.append(new)
    still = run.sign_in(OWNER, owner_pw)[0]
    run.check(
        "FinHive makes the new password; the old one works until it is saved",
        (code, still) == (200, 200) and len(new) > 12,
        (code, still),
    )
    saved = run.call("POST", "/api/account/password/saved", token=first)[0]
    signed = run.sign_in(OWNER, new)
    run.check(
        "The new password signs in after 'I saved it'",
        (saved, signed[0]) == (204, 200),
        (saved, signed[0]),
    )
    old = run.sign_in(OWNER, owner_pw)[0], run.call("GET", "/api/securities", token=first)[0]
    run.check("The old password and the old session are closed", old == (401, 401), old)

    owner = signed[1]["access_token"]
    add = {"email": "new@example.test", "role": "bookkeeper", "current_password": new}
    code, member = run.call("POST", "/api/account/team", add, owner)
    temporary = member.get("password", "")
    run.secrets.append(temporary)
    start = run.token("new@example.test", temporary)
    blocked = run.call("GET", "/api/securities", token=start)[0]
    run.check(
        "A new member's temporary password opens nothing but the change",
        (code, blocked) == (201, 403),
        (code, blocked),
    )
    own = run.call("POST", "/api/account/password", {"current_password": temporary}, start)[1][
        "password"
    ]
    run.secrets.append(own)
    run.call("POST", "/api/account/password/saved", token=start)
    member_token = run.token("new@example.test", own)
    code = run.call("GET", "/api/securities", token=member_token)[0]
    run.check("After the change the member can work", code == 200, code)

    team = run.call("GET", "/api/account/team", token=owner)[1]["members"]
    person = next(m["user_id"] for m in team if m["email"] == "new@example.test")
    mine = {"current_password": new}
    off = run.call("POST", f"/api/account/team/{person}/off", mine, owner)[0]
    shut = (
        run.call("GET", "/api/securities", token=member_token)[0],
        run.sign_in("new@example.test", own)[0],
    )
    run.check(
        "A member who is switched off is out at once",
        off in (200, 204) and shut[0] in (401, 403) and shut[1] == 401,
        (off, shut),
    )
    run.call("POST", f"/api/account/team/{person}/on", mine, owner)
    code, got = run.call("POST", f"/api/account/team/{person}/password", mine, owner)
    run.secrets.append(got.get("password", ""))
    closed = run.sign_in("new@example.test", own)[0]
    must = run.call("GET", "/api/me", token=run.token("new@example.test", got["password"]))[1]
    run.check(
        "An owner's reset closes the old password and must be changed",
        (code, closed, must.get("must_change")) == (200, 401, True),
        (code, closed, must),
    )
    return new


def pc(run: Run) -> None:
    keys, second = run.tmp / "key-drive", run.tmp / "new-key-drive"
    keys.mkdir()
    second.mkdir()
    page = {"X-FinHive-Session": "cookie"}
    db = run.tmp / "data/finhive.db"
    pw = "Made-Up-Owner-2026"
    run.secrets.append(pw)

    said = run.start()
    run.check("FinHive starts on an empty folder", not said, said)
    health = run.call("GET", "/api/admin/health")[1]
    run.check(
        f"The ledger has the newest database version ({HEAD[:4]})",
        health.get("ledger_revision") == HEAD,
        health,
    )
    code = run.call("POST", "/api/auth/setup", {"email": OWNER, "password": pw}, headers=page)[0]
    again = run.call("POST", "/api/auth/setup", {"email": BOOK, "password": pw}, headers=page)[0]
    run.check(
        "The first start makes one owner, and only one", code == 204 and again >= 400, (code, again)
    )
    owner = run.token(OWNER, pw)
    state = run.call("GET", "/api/key/state")[1]["state"]
    early = run.call("GET", "/api/securities", token=owner)[0]
    run.check(
        "FinHive opens no list before the key has its place",
        state == "setup" and early >= 400,
        (state, early),
    )

    code, backup = run.call("POST", "/api/account/key/backup", {"current_password": pw}, owner)
    words = backup["passphrase"].replace(".", " ").split()
    run.secrets.append(backup["passphrase"])
    move = {"current_password": pw, "folder": str(keys), "words": ["wrong", "words"]}
    wrong = run.call("POST", "/api/key/move", move, owner)[0]
    move["words"] = [words[1], words[4]]
    code, got = run.call("POST", "/api/key/move", move, owner)
    inside = list((run.tmp / "data").rglob("master_key.key"))
    run.check(
        "The key moves only with the right backup words, and leaves no copy behind",
        wrong >= 400 and code == 200 and not inside and (keys / "master_key.key").exists(),
        (wrong, code, got, inside),
    )

    pw = password_checks(run, pw)
    owner = run.token(OWNER, pw)
    people = {}
    for email, role in ((BOOK, "bookkeeper"), (VIEW, "viewer")):
        add = {"email": email, "role": role, "current_password": pw}
        temporary = run.call("POST", "/api/account/team", add, owner)[1]["password"]
        start = run.token(email, temporary)
        people[email] = run.call(
            "POST", "/api/account/password", {"current_password": temporary}, start
        )[1]["password"]
        run.call("POST", "/api/account/password/saved", token=start)
        run.secrets += [temporary, people[email]]
    run.secrets_of = people
    ledger_checks(run, owner, run.token(BOOK, people[BOOK]), run.token(VIEW, people[VIEW]))
    count = len(run.items("/api/deposits", owner))

    second_start = run.tool("-c", START_PC, str(run.port))
    run.check(
        "A second FinHive on the same folder does not start twice",
        "already open" in second_start[1].lower(),
        second_start,
    )

    # ---- the encryption key -------------------------------------------------------------------
    code, got = run.call("POST", "/api/account/key/rotate", {}, owner)
    ended = run.call("GET", "/api/securities", token=owner)[0]
    owner = run.token(OWNER, pw)
    run.check(
        "A new key is made (version 2), and every session ends",
        code == 200 and got.get("version") == 2 and ended == 401,
        (code, got, ended),
    )
    names = [d["borrower_name"] for d in run.items("/api/deposits", owner)]
    run.check("All data reads back under the new key", len(names) == count and NAME in names, names)
    status = run.call("GET", "/api/account/key", token=owner)[1]
    run.check(
        "FinHive asks for a backup of the new key",
        status["backup_due"] or status["backup_outdated"],
        status,
    )
    fresh = run.call("POST", "/api/account/key/backup", {"current_password": pw}, owner)[1]
    run.secrets.append(fresh["passphrase"])
    run.call("POST", "/api/account/key/backup/saved", {}, owner)

    run.stop()
    data = b"".join(f.read_bytes() for f in db.parent.glob("finhive.db*") if f.is_file())
    readable = [
        w for w in (PAN, NAME, "ravi depositor") if w.encode() in data.lower() or w.encode() in data
    ]
    run.check(
        "The ledger file shows no name and no PAN",
        b"SQLite format 3" in data and not readable,
        readable,
    )

    said = run.start()
    owner = run.token(OWNER, pw)
    run.check(
        "After a restart the data, the new password and the key are still there",
        not said and len(run.items("/api/deposits", owner)) == count,
        said,
    )

    lock_checks(run, keys, owner, run.token(BOOK, people[BOOK]), pw, count)
    owner = run.token(OWNER, pw)

    run.stop()
    keys.rename(run.tmp / "drive-in-a-pocket")
    said = run.start()
    locked = (
        run.call("GET", "/api/key/state")[1],
        run.call("GET", "/api/securities", token=owner)[0],
    )
    run.check(
        "Without the key drive FinHive is locked and shows nothing",
        not said and locked[0].get("state") == "locked" and locked[1] == 423,
        (said, locked),
    )
    (run.tmp / "drive-in-a-pocket").rename(keys)
    state = run.call("POST", "/api/key/look-again", {}, headers=page)[1]
    run.check("The drive is back, and FinHive opens", state.get("state") == "open", state)

    run.stop()
    shutil.rmtree(keys)
    run.start()
    restore = {"backup": backup["file_text"], "words": backup["passphrase"], "folder": str(second)}
    old = run.call("POST", "/api/key/restore", restore, headers=page)
    restore |= {"backup": fresh["file_text"], "words": "six words that are not right"}
    wrong = run.call("POST", "/api/key/restore", restore, headers=page)
    run.check(
        "A lost key: the old backup and wrong words do not open the ledger",
        old[0] >= 400 and wrong[0] >= 400,
        (old, wrong),
    )
    restore["words"] = fresh["passphrase"]
    code, state = run.call("POST", "/api/key/restore", restore, headers=page)
    owner = run.token(OWNER, pw)
    run.check(
        "A lost key: the new backup opens it, at a new place",
        code == 200
        and state.get("state") == "open"
        and len(run.items("/api/deposits", owner)) == count,
        (code, state),
    )
    run.last_checks()


def lock_checks(run: Run, keys: Path, owner: str, book: str, pw: str, count: int) -> None:
    """Lock, Lock down, the security record and the AI service's key (Q243 to Q247)."""
    away, page = run.tmp / "drive-in-a-pocket", {"X-FinHive-Session": "cookie"}

    def state() -> dict:
        return run.call("GET", "/api/key/state")[1]

    code = run.call("POST", "/api/key/lock", {}, book)[0]
    shut = run.call("GET", "/api/securities", token=owner)[0]
    run.check(
        "Lock closes the ledger at once, for everybody",
        code == 204 and shut == 423 and state().get("locked_by") == "manual",
        (code, shut, state()),
    )
    keys.rename(away)
    for _ in range(20):  # FinHive looks for the drive once a second, and then the screen says so
        if not state().get("needs_sign_in"):
            break
        time.sleep(0.5)
    away.rename(keys)
    back = run.call("POST", "/api/key/look-again", {}, headers=page)[1]
    run.check(
        "The drive taken out and put back opens it, with the same session",
        back.get("state") == "open" and len(run.items("/api/deposits", owner)) == count,
        back,
    )
    run.call("POST", "/api/key/lock", {}, owner)
    asked = state().get("needs_sign_in")
    run.call("POST", "/api/key/look-again", {}, headers=page)
    old = run.call("GET", "/api/securities", token=owner)[0]
    owner = run.token(OWNER, pw)
    run.check(
        "A drive that stayed in: FinHive asks for the password",
        asked is True and old == 401 and len(run.items("/api/deposits", owner)) == count,
        (asked, old),
    )
    refused = run.call("POST", "/api/key/lock-down", {}, run.token(BOOK, run.secrets_of[BOOK]))[0]
    code = run.call("POST", "/api/key/lock-down", {}, owner)[0]
    said = state()
    run.stop()
    run.start()
    old = run.call("GET", "/api/securities", token=owner)[0]
    owner = run.token(OWNER, pw)
    run.check(
        "Lock down (owner only) ends every session, and a restart does not go round it",
        refused == 403
        and code == 204
        and said.get("locked_by") == "lockdown"
        and old == 401,
        (refused, code, old, said),
    )
    record = run.call("GET", "/api/security/activity", token=owner)[1]
    seen = {i["action"] for i in record["items"]}
    wanted = {"signed_in", "sign_in_failed", "pan_shown", "key_moved", "key_replaced", "locked_down"}
    run.check("The security record has what happened", wanted <= seen, wanted - seen)

    ai_key = "sk-or-made-up-0123456789"
    run.secrets.append(ai_key)
    code = run.call("PUT", "/api/security/ask-key", {"api_key": ai_key}, owner)[0]
    kept = run.call("GET", "/api/security/ask-key", token=owner)
    raw = b"".join(f.read_bytes() for f in (run.tmp / "data").glob("finhive.db*") if f.is_file())
    run.check(
        "The AI service's key is saved encrypted, and is not shown again",
        code == 204
        and kept[1] == {"kept_in": "finhive", "in_env_file": False}
        and ai_key.encode() not in raw,
        (code, kept),
    )


# ---- the web app with a separate database --------------------------------------------------------


def new_key() -> str:
    return base64.b64encode(secrets.token_bytes(32)).decode()


def hosted(run: Run, url) -> None:
    host = f"127.0.0.1:{run.port}"
    run.headers = {
        "Origin": WEB,
        "X-FinHive-Proxy-Key": "p" * 24,
        "X-FinHive-Client-IP": "203.0.113.9",
    }
    run.env |= {
        "PORT": str(run.port),
        "FINHIVE_HOSTED": "1",
        "FINHIVE_DATABASE_URL": url.render_as_string(hide_password=False),
        "FINHIVE_ALLOWED_HOSTS": host,
        "FINHIVE_PUBLIC_ORIGIN": WEB,
        "FINHIVE_PROXY_KEY": "p" * 24,
        "FINHIVE_KEY_VERSION": "1",
        "FINHIVE_MASTER_KEY_V1": new_key(),
    }
    run.secrets.append(run.env["FINHIVE_MASTER_KEY_V1"])


def stored_text(url) -> str:
    """Every stored value of the database, as text."""
    from sqlalchemy import create_engine, text

    engine = create_engine(url)
    try:
        with engine.connect() as c:
            tables = c.execute(text("select tablename from pg_tables where schemaname='finhive'"))
            return "\n".join(
                str(tuple(bytes(v) if isinstance(v, memoryview) else v for v in row))
                for (name,) in tables.all()
                for row in c.execute(text(f'select * from finhive."{name}"'))
            )
    finally:
        engine.dispose()


def server(run: Run, throwaway) -> None:
    from finhive_app.infrastructure.database.row_security import tables_without_rls
    from sqlalchemy import create_engine

    with throwaway() as url:
        hosted(run, url)
        key1 = run.env["FINHIVE_MASTER_KEY_V1"]
        for name, what in (
            ("FINHIVE_PROXY_KEY", "the proxy key"),
            ("FINHIVE_ALLOWED_HOSTS", "the allowed hosts"),
            ("FINHIVE_MASTER_KEY_V1", "the encryption key"),
        ):
            said = run.start({name: None})
            reason = "encryption key" if "MASTER" in name else name
            run.check(
                f"The server does not start without {what}, and says why",
                reason in said and key1 not in said,
                said or "it started",
            )
        said = run.start({"FINHIVE_GO_LIVE": "1"})
        run.check(
            "Real-data mode does not start without Supabase sign-in",
            "supabase" in said,
            said or "it started",
        )

        code, out = run.tool("-m", "finhive_app.tools.upgrade_ledger")
        run.check(
            "The database upgrade waits for a confirmed backup", code != 0 and "backup" in out, out
        )
        code, out = run.tool("-m", "finhive_app.tools.upgrade_ledger", "--backup-confirmed")
        run.check("The database upgrade runs", code == 0, out)
        code, out = run.tool("-m", "finhive_app.infrastructure.seed")
        pw = "Made-Up-Server-2026"
        run.secrets.append(pw)
        made = run.tool("-c", SEED_ACCOUNTS, pw)
        run.check(
            "The made-up ledger and three accounts are in place",
            code == 0 and made[0] == 0,
            (out, made),
        )

        said = run.start()
        health = run.call("GET", "/api/admin/health")[1]
        run.check(
            f"The server starts on the database, at version {HEAD[:4]}",
            not said and health.get("ledger_revision") == HEAD,
            said or health,
        )
        engine = create_engine(url)
        open_tables = tables_without_rls(engine)
        engine.dispose()
        run.check("Row-level security is on for every table", not open_tables, open_tables)
        codes = (
            run.call("GET", "/api/admin/health", headers={"Host": "evil.example"})[0],
            run.call("GET", "/api/docs")[0],
        )
        run.check("Another host name and the API pages are refused", codes == (400, 404), codes)

        global OWNER
        OWNER = "owner@finhive.local"
        pw2 = password_checks(run, pw)
        owner = run.token(OWNER, pw2)
        ledger_checks(
            run,
            owner,
            run.token("bookkeeper@finhive.local", pw),
            run.token("viewer@finhive.local", pw),
        )
        count = len(run.items("/api/deposits", owner)), len(run.items("/api/securities", owner))

        stored = stored_text(url)
        readable = [w for w in (PAN, NAME, "ravi depositor", "vikram sharma") if w in stored]
        run.check(
            "The database shows no name and no PAN", len(stored) > 1000 and not readable, readable
        )

        # ---- the key, on a server ---------------------------------------------------------------
        code, got = run.call("POST", "/api/account/key/rotate", {}, owner)
        run.check(
            "'Make a new key' is refused on a server, with a reason", code == 409, (code, got)
        )
        key2 = new_key()
        both = {"FINHIVE_KEY_VERSION": "2", "FINHIVE_MASTER_KEY_V2": key2}
        run.secrets.append(key2)
        tool = ("-m", "finhive_app.tools.rotate_server_key")
        refused = run.tool(*tool, env=both)
        run.check("The server key change waits for a confirmed backup", refused[0] != 0, refused)
        said = run.start(both)
        run.check("The server runs with the old and the new key", not said, said)
        code, out = run.tool(*tool, "--backup-confirmed", env=both)
        moved = re.search(r"(\d+) rows re-encrypted under key version 2", out)
        run.check(
            "The key change moves the rows to key 2", code == 0 and moved and int(moved[1]) > 0, out
        )
        again = run.tool(*tool, "--backup-confirmed", env=both)
        run.check(
            "A second key change moves nothing",
            again[0] == 0 and re.search(r"\b0 rows", again[1]),
            again,
        )
        said = run.start()
        run.check(
            "The old key alone no longer opens the ledger",
            "encryption key" in said,
            said or "it started",
        )
        only2 = both | {"FINHIVE_MASTER_KEY_V1": None}
        said = run.start(only2)
        owner = run.token(OWNER, pw2)
        now = len(run.items("/api/deposits", owner)), len(run.items("/api/securities", owner))
        run.check(
            "The new key alone opens it, with every row",
            not said and now == count,
            (said, now, count),
        )

        # ---- a backup of the database, restored somewhere else -----------------------------------
        if shutil.which("pg_dump") and shutil.which("pg_restore"):
            plain = url.set(drivername="postgresql")
            file = run.tmp / "ledger.dump"
            run.stop()
            dump = subprocess.run(
                ["pg_dump", "-Fc", "-f", str(file), plain.render_as_string(hide_password=False)],
                capture_output=True,
                text=True,
            )
            with throwaway() as other:
                back = other.set(drivername="postgresql").render_as_string(hide_password=False)
                rest = subprocess.run(
                    ["pg_restore", "--no-owner", "-d", back, str(file)],
                    capture_output=True,
                    text=True,
                )
                said = run.start(
                    only2 | {"FINHIVE_DATABASE_URL": other.render_as_string(hide_password=False)}
                )
                rows = (
                    (0, 0)
                    if said
                    else tuple(
                        len(run.items(p, run.token(OWNER, pw2)))
                        for p in ("/api/deposits", "/api/securities")
                    )
                )
                run.check(
                    "A database backup restores into a new database and opens",
                    rows == count,
                    (dump.stderr, rest.stderr, said, rows),
                )
                run.stop()
        else:
            run.check(
                "A database backup restores into a new database and opens",
                False,
                "pg_dump is not installed",
            )
        run.last_checks(only2)


class Supabase:
    """A stand-in for Supabase sign-in on this computer: accounts, sessions, tokens, public keys
    and the admin calls. Errors have the real shape, {"error_code": ..., "msg": ...}."""

    ANON = "made-up-anon-key"

    def __init__(self) -> None:
        import jwt
        from cryptography.hazmat.primitives.asymmetric import rsa

        self.secret = "sb_secret_" + secrets.token_hex(16)  # made up, new on every run
        self.people: dict[str, list[str]] = {}  # email -> [user id, password]
        self.sessions: dict[str, str] = {}  # session id -> email
        self.refreshes: dict[str, str] = {}  # refresh token -> session id
        self.down = 0  # 503 or 429: every call answers that
        self.weak = False  # True: every new password is "too weak"
        self.admin_down = False  # True: only the admin calls answer 503
        self.signer = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.public = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(self.signer.public_key()))
        self.public |= {"kid": "k1", "alg": "RS256", "use": "sig"}
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args) -> None: ...

            def handle_any(self) -> None:
                length = int(self.headers["Content-Length"] or 0)
                sent = json.loads(self.rfile.read(length) or b"{}")
                path, _, query = self.path.partition("?")
                if outer.down:
                    error = "over_request_rate_limit" if outer.down == 429 else "unexpected_failure"
                    code, body = outer.refuse(outer.down, error)
                else:
                    code, body = outer.answer(self.command, path, query, self.headers, sent)
                data = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_PUT = do_DELETE = handle_any

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.http.server_port}"
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    def add(self, email: str, password: str) -> str:
        email = email.lower()
        self.people[email] = [str(uuid.uuid4()), password]
        return self.people[email][0]

    @staticmethod
    def refuse(code: int, error: str) -> tuple[int, dict]:
        return code, {"code": code, "error_code": error, "msg": f"stand-in: {error}"}

    def end_sessions(self, email: str, keep: str = "") -> None:
        for sid, who in list(self.sessions.items()):
            if who == email and sid != keep:
                del self.sessions[sid]

    def new_password(self, email: str, password: str | None) -> tuple[int, dict] | None:
        """Change it, or the refusal to answer."""
        if not password or self.weak or len(password) < 8:
            return self.refuse(422, "weak_password")
        if password == self.people[email][1]:
            return self.refuse(422, "same_password")
        self.people[email][1] = password
        return None

    def user(self, email: str) -> dict:
        return {"id": self.people[email][0], "email": email}

    def tokens(self, email: str, sid: str) -> tuple[int, dict]:
        import jwt

        now = int(time.time())
        claims = {"sub": self.people[email][0], "email": email, "aud": "authenticated"}
        claims |= {"iat": now, "exp": now + 600, "iss": f"{SUPABASE}/auth/v1", "session_id": sid}
        access = jwt.encode(claims, self.signer, algorithm="RS256", headers={"kid": "k1"})
        refresh = secrets.token_hex(16)
        self.sessions[sid], self.refreshes[refresh] = email, sid
        answer = {"access_token": access, "refresh_token": refresh, "expires_at": now + 600}
        return 200, answer | {"user": self.user(email)}

    def session_of(self, bearer: str) -> tuple[str, str]:
        """(email, session id) of a live access token, else ("", "")."""
        import jwt

        try:
            claims = jwt.decode(
                bearer, self.signer.public_key(), ["RS256"], audience="authenticated"
            )
        except jwt.PyJWTError:
            return "", ""
        sid = claims["session_id"]
        return self.sessions.get(sid, ""), sid

    def answer(self, method, path, query, headers, sent) -> tuple[int, dict]:
        if path.endswith("/jwks.json"):
            return 200, {"keys": [self.public]}
        bearer = (headers.get("Authorization") or "").removeprefix("Bearer ")
        if path.startswith("/auth/v1/admin/"):
            if (headers.get("apikey"), bearer) != (self.secret, self.secret):
                return self.refuse(403, "not_admin")
            if self.admin_down:
                return self.refuse(503, "unexpected_failure")
            return self.admin(method, path.removeprefix("/auth/v1/admin/users"), sent)
        if headers.get("apikey") != self.ANON:
            return self.refuse(401, "no_authorization")
        if (method, path) == ("POST", "/auth/v1/token"):
            if "grant_type=refresh_token" in query:
                sid = self.refreshes.pop(sent.get("refresh_token"), "")
                if sid not in self.sessions:
                    return self.refuse(400, "refresh_token_not_found")
                return self.tokens(self.sessions[sid], sid)
            email = str(sent.get("email", "")).lower()
            if email not in self.people or self.people[email][1] != sent.get("password"):
                return self.refuse(400, "invalid_credentials")
            return self.tokens(email, str(uuid.uuid4()))
        email, sid = self.session_of(bearer)
        if not email:
            return self.refuse(403, "session_not_found")
        if (method, path) == ("POST", "/auth/v1/logout"):
            if "scope=local" in query:
                del self.sessions[sid]
            else:
                self.end_sessions(email, keep=sid if "scope=others" in query else "")
            return 200, {}
        if (method, path) == ("PUT", "/auth/v1/user"):
            if sent.get("current_password") != self.people[email][1]:  # the setting is on
                return self.refuse(400, "invalid_credentials")
            refused = self.new_password(email, sent.get("password"))
            if refused:
                return refused
            self.end_sessions(email, keep=sid)
            return 200, self.user(email)
        return self.refuse(404, "not_found")

    def admin(self, method: str, rest: str, sent: dict) -> tuple[int, dict]:
        if (method, rest) == ("POST", ""):
            email = str(sent.get("email", "")).lower()
            if email in self.people:
                return self.refuse(422, "email_exists")
            if self.weak or sent.get("email_confirm") is not True:
                return self.refuse(422, "weak_password" if self.weak else "validation_failed")
            self.add(email, sent.get("password", ""))
            return 200, self.user(email)
        user_id = rest.strip("/")
        email = next((e for e, p in self.people.items() if p[0] == user_id), None)
        if email is None:
            return self.refuse(404, "user_not_found")
        if method == "PUT":
            if "password" in sent:
                refused = self.new_password(email, sent["password"])
                if refused:
                    return refused
                self.end_sessions(email)
        elif method == "DELETE":
            self.end_sessions(email)
            del self.people[email]
            return 200, {}
        elif method != "GET":
            return self.refuse(405, "validation_failed")
        return 200, self.user(email)


def another_address(run: Run) -> None:
    """Count the next wrong tries for a new internet address: 5 from one address lock it."""
    last = int(run.headers["X-FinHive-Client-IP"].rsplit(".", 1)[1])
    run.headers["X-FinHive-Client-IP"] = f"203.0.113.{last + 1}"


def own_change(run: Run, email: str, password: str) -> tuple[str, tuple[int, int]]:
    """The two calls of 'change my password'. Returns the new password and the two answers."""
    token = run.token(email, password)
    body = {"current_password": password}
    code, got = run.call("POST", "/api/account/password", body, token)
    new = got.get("password", "")
    run.secrets.append(new)
    saved = run.call("POST", "/api/account/password/saved", body | {"new_password": new}, token)
    return new, (code, saved[0])


def refusal(answer: tuple[int, dict]) -> tuple[int, str | None]:
    return answer[0], answer[1].get("code")


def account_checks(run: Run, fake: Supabase, pw: str) -> str:
    """Passwords and the team with Supabase sign-in. Returns the owner's new password."""
    another_address(run)
    signed = run.sign_in(OWNER, pw)[1]
    old, old_refresh = signed["access_token"], signed["refresh_token"]
    mine = run.call("GET", "/api/account", token=old)
    code, got = run.call("POST", "/api/account/password", {"current_password": pw}, old)
    new = got.get("password", "")
    run.secrets.append(new)
    before = run.sign_in(OWNER, pw)[0], run.call("GET", "/api/securities", token=old)[0]
    run.check(
        "Own password: FinHive makes it, and nothing changes before 'I saved it'",
        (mine[1].get("sign_in"), code, before) == ("supabase", 200, (200, 200))
        and len(new) > 12
        and fake.people[OWNER][1] == pw,
        (mine, code, before),
    )
    time.sleep(1.1)  # a token of an earlier second than the change is what must be refused
    body = {"current_password": pw, "new_password": new}
    saved = run.call("POST", "/api/account/password/saved", body, old)
    after = (
        run.sign_in(OWNER, new)[0],
        run.sign_in(OWNER, pw)[0],
        run.call("GET", "/api/securities", token=old)[0],
        run.call("POST", "/api/auth/refresh", {"refresh_token": old_refresh})[0],
    )
    run.check(
        "After 'I saved it' the new password works; the old one and the old session do not",
        saved[0] == 204 and after == (200, 401, 401, 401),
        (saved, after),
    )
    pw = new

    owner = run.token(OWNER, pw)
    hand = {"current_password": pw, "new_password": "Made-Up-By-Hand-2026"}
    by_hand = refusal(run.call("POST", "/api/account/password/saved", hand, owner))
    offered = run.call("POST", "/api/account/password", {"current_password": pw}, owner)[1]
    run.secrets.append(offered.get("password", ""))
    fake.weak = True
    body = {"current_password": pw, "new_password": offered.get("password", "")}
    weak = refusal(run.call("POST", "/api/account/password/saved", body, owner))
    fake.weak = False
    run.check(
        "A password made by hand, or one that Supabase calls weak, is refused",
        by_hand == weak == (409, "password_refused") and fake.people[OWNER][1] == pw,
        (by_hand, weak),
    )

    email = "new@example.test"
    add = {"email": email, "role": "bookkeeper", "current_password": pw}
    code, got = run.call("POST", "/api/account/team", add, owner)
    temporary = got.get("password", "")
    run.secrets.append(temporary)
    start = run.token(email, temporary)
    me = run.call("GET", "/api/me", token=start)[1]
    held = refusal(run.call("GET", "/api/securities", token=start))
    run.check(
        "A new bookkeeper is held at 'choose a new password'",
        (code, me.get("must_change"), held) == (201, True, (403, "password_change_required")),
        (code, me, held),
    )
    member_pw, codes = own_change(run, email, temporary)
    member = run.token(email, member_pw)
    opened = run.call("GET", "/api/securities", token=member)[0]
    run.check(
        "Their own change opens the app",
        codes == (200, 204) and opened == 200,
        (codes, opened),
    )

    team = run.call("GET", "/api/account/team", token=owner)[1]
    person = next(m["user_id"] for m in team["members"] if m["email"] == email)
    step = {"current_password": pw}
    off = run.call("POST", f"/api/account/team/{person}/off", step, owner)[0]
    shut = run.call("GET", "/api/securities", token=member)[0]
    fresh = run.sign_in(email, member_pw)
    if fresh[0] == 200:  # Supabase still knows the password; FinHive must refuse the person
        again = run.call("GET", "/api/securities", token=fresh[1]["access_token"])[0]
    else:
        again = fresh[0]
    run.check(
        "A member who is switched off is refused at once, also after a new sign-in",
        off == 204 and shut in (401, 403) and again in (401, 403),
        (off, shut, again),
    )
    on = run.call("POST", f"/api/account/team/{person}/on", step, owner)[0]
    again = run.call("GET", "/api/securities", token=member)[0]
    signed = run.sign_in(email, member_pw)
    back = run.call("GET", "/api/securities", token=signed[1].get("access_token"))[0]
    run.check(
        "Switched on again, they work again, also after a new sign-in",
        (on, again, signed[0], back) == (204, 200, 200, 200),
        (on, again, signed[0], back),
    )

    signed = run.sign_in(email, member_pw)[1]
    time.sleep(1.1)
    fake.admin_down = True  # the owner's password is checked, the change itself gets no answer
    said = refusal(run.call("POST", f"/api/account/team/{person}/password", step, owner))
    fake.admin_down = False
    held = run.call("GET", "/api/securities", token=signed["access_token"])[0]
    me = run.call("GET", "/api/me", token=run.token(email, member_pw))[1]
    run.check(
        "A reset with no answer from Supabase is 503; the person is signed out and must change",
        (said, held, me.get("must_change")) == ((503, "signin_unavailable"), 401, True),
        (said, held, me),
    )

    signed = run.sign_in(email, member_pw)[1]
    time.sleep(1.1)
    code, got = run.call("POST", f"/api/account/team/{person}/password", step, owner)
    reset_pw = got.get("password", "")
    run.secrets.append(reset_pw)
    after = (
        run.call("GET", "/api/securities", token=signed["access_token"])[0],
        run.call("POST", "/api/auth/refresh", {"refresh_token": signed["refresh_token"]})[0],
        run.sign_in(email, member_pw)[0],
    )
    me = run.call("GET", "/api/me", token=run.token(email, reset_pw))[1]
    run.check(
        "A reset signs the person out at once, and the given password must be changed",
        (code, after, me.get("must_change")) == (200, (401, 401, 401), True),
        (code, after, me),
    )

    another_address(run)
    wrong = {"current_password": "not-my-password"}
    said = refusal(run.call("POST", f"/api/account/team/{person}/off", wrong, owner))
    run.check(
        "A wrong owner password is 400, and nothing changes",
        said == (400, "wrong_password"),
        said,
    )
    taken = add | {"email": BOOK}
    said = refusal(run.call("POST", "/api/account/team", taken, owner))
    run.check("An email that has an account is 409", said == (409, "email_exists"), said)

    another_address(run)
    fake.down = 503
    other = add | {"email": "later@example.test"}
    answers = [
        refusal(run.call("POST", "/api/account/password", step, owner)) for _ in range(6)
    ] + [refusal(run.call("POST", "/api/account/team", other, owner))]
    fake.down = 0
    works = run.call("POST", "/api/account/password", step, owner)
    run.secrets.append(works[1].get("password", ""))
    run.check(
        "Supabase down is 503, never 'wrong password', and counts as no wrong try",
        set(answers) == {(503, "signin_unavailable")} and works[0] == 200,
        (answers, works[0]),
    )

    another_address(run)
    good = {"email": OWNER, "password": pw}
    for status in (503, 429):
        signed = run.sign_in(OWNER, pw)[1]
        keep = {"refresh_token": signed.get("refresh_token", "")}
        fake.down = status
        answers = [refusal(run.sign_in(OWNER, pw)) for _ in range(6)]
        answers.append(refusal(run.call("POST", "/api/auth/refresh", keep)))
        fake.down = 0
        after = (
            run.call("GET", "/api/securities", token=signed.get("access_token"))[0],
            run.call("POST", "/api/auth/refresh", keep)[0],
            run.call("POST", "/api/auth/token", good)[0],
        )
        run.check(
            f"Supabase answers {status}: sign-in and refresh are 503, the session and the "
            "password work afterwards",
            set(answers) == {(503, "signin_unavailable")} and after == (200, 200, 200),
            (answers, after),
        )

    # ---- the same server without the secret key -----------------------------------------------
    said = run.start({"SUPABASE_SECRET_KEY": None})
    another_address(run)
    new, codes = own_change(run, OWNER, pw)
    pw = new if codes == (200, 204) else pw
    owner = run.token(OWNER, pw)
    step = {"current_password": pw}
    off = run.call("POST", f"/api/account/team/{person}/off", step, owner)[0]
    on = run.call("POST", f"/api/account/team/{person}/on", step, owner)[0]
    run.check(
        "Without the secret key, the own password change and switch off and on still work",
        not said and codes == (200, 204) and (off, on) == (204, 204),
        (said, codes, off, on),
    )
    add = {"email": "later@example.test", "role": "viewer", "current_password": pw}
    answers = [
        refusal(run.call("POST", "/api/account/team", add, owner)),
        refusal(run.call("POST", f"/api/account/team/{person}/password", step, owner)),
    ]
    team = run.call("GET", "/api/account/team", token=owner)[1]
    run.check(
        "Without the secret key, add and reset are 409, and the screen is told",
        set(answers) == {(409, "team_key_missing")}
        and team.get("can_add") is False
        and not any(m["can_reset"] for m in team.get("members", [{"can_reset": True}])),
        (answers, team),
    )
    return pw


def real(run: Run, throwaway) -> None:
    fake = Supabase()
    with throwaway() as url:
        hosted(run, url)
        run.env |= {
            "FINHIVE_GO_LIVE": "1",
            "FINHIVE_AUTH_PROVIDER": "supabase",
            "SUPABASE_URL": SUPABASE,
            "E2E_STAND_IN": fake.url,
            "SUPABASE_ANON_KEY": fake.ANON,
            "SUPABASE_SECRET_KEY": fake.secret,
        }
        run.secrets.append(fake.secret)
        roles = {OWNER: "owner", BOOK: "bookkeeper", VIEW: "viewer", "stranger@example.test": None}
        pw = "Made-Up-Supabase-2026"
        run.secrets.append(pw)
        code, out = run.tool("-m", "finhive_app.tools.upgrade_ledger", "--backup-confirmed")
        results = [code]
        for email, role in roles.items():
            user_id = fake.add(email, pw)
            if role:
                results.append(
                    run.tool(
                        "-m",
                        "finhive_app.tools.add_member",
                        "--user-id",
                        user_id,
                        "--role",
                        role,
                    )[0]
                )
        run.check(
            "The empty database is ready, with an owner, a bookkeeper and a viewer",
            results == [0] * 4,
            (results, out),
        )
        said = run.start()
        run.check("Real-data mode starts with Supabase sign-in", not said, said)
        if said:
            return
        got = {e: run.call("GET", "/api/me", token=run.token(e, pw)) for e in roles}
        seen = {e: g[1].get("role") if g[0] == 200 else None for e, g in got.items()}
        run.check(
            "Each person gets the role that you gave, and a stranger gets nothing",
            seen == roles,
            seen,
        )
        bad = (
            run.sign_in(OWNER, "not-the-password")[0],
            run.call("GET", "/api/securities", token="made.up.token")[0],
        )
        run.check("A wrong password and a made-up token are refused", bad == (401, 401), bad)
        owner, book, view = (run.token(e, pw) for e in (OWNER, BOOK, VIEW))
        ledger_checks(run, owner, book, view)
        count = len(run.items("/api/deposits", owner))

        fake.people[OWNER][1] = pw + "-new"
        codes = run.sign_in(OWNER, pw)[0], run.sign_in(OWNER, pw + "-new")[0]
        run.check(
            "A password changed in Supabase works in FinHive at once", codes == (401, 200), codes
        )
        owner_pw = account_checks(run, fake, pw + "-new")
        stored = stored_text(url)
        found = [n for n, s in enumerate(run.secrets) if s and s in stored]
        run.check(
            "The database holds no password, no generated one either, and no Supabase key",
            len(stored) > 1000 and not found,
            found,
        )

        run.stop()
        shutil.rmtree(run.tmp / "data")
        said = run.start()
        rows = [] if said else run.items("/api/deposits", run.token(OWNER, owner_pw))
        run.check(
            "The web app is thrown away and started again empty: the data is still in the database",
            len(rows) == count > 0,
            (said, len(rows)),
        )
        # The log check must cover every address and account id too.
        run.secrets += [*roles, *fake.people, "new@example.test", "later@example.test"]
        run.secrets += [person[0] for person in fake.people.values()]
        run.last_checks()
    fake.http.shutdown()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("track", choices=("pc", "server", "real"))
    track = parser.parse_args().track
    run = Run(track, {"pc": 8871, "server": 8872, "real": 8873}[track])
    try:
        if track == "pc":
            pc(run)
        else:
            from tests import postgres_support as pg

            address = pg.server_url_for_tests()
            if address is None:
                print(f"Set {pg.TEST_POSTGRES_ENV} to a test server first. Nothing ran.")
                return 2
            {"server": server, "real": real}[track](run, lambda: pg.throwaway_database(address))
    except Exception as exc:  # noqa: BLE001 - a stop in the middle is a failed run, with its place
        import traceback

        run.check("The run reached its end", False, f"{type(exc).__name__}: {exc}")
        traceback.print_exc()
    finally:
        run.close()
    print(
        f"\n{track}: {run.count - len(run.failed)} of {run.count} passed. "
        f"Failed: {', '.join(run.failed) or 'none'}"
    )
    return 1 if run.failed else 0


if __name__ == "__main__":
    sys.exit(main())
