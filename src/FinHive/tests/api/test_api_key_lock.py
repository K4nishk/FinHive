"""Lock, the idle lock and Lock down (Q243, Q245), the sign-in key (Q241) and the advice to make
a new key (Q249). Real Container, real local sign-in, a throwaway ledger, a pretend drive."""

from __future__ import annotations

import gc
import json
import time
import weakref
from datetime import date, timedelta
from types import SimpleNamespace

import pytest
from finhive_app import config
from finhive_app.api import key_gate
from finhive_app.application.interfaces.identity import Membership, Role
from finhive_app.infrastructure.auth.local_provider import LocalIdentityProvider
from finhive_app.infrastructure.database.session import DatabaseSession
from finhive_app.infrastructure.security import key_log, key_provider, key_rotation
from finhive_app.infrastructure.security.lock_state import LockState

from tests.api import test_api_key_locked as _locked
from tests.api.test_api_key_locked import PAGE, _client, _gate

drive = _locked.drive
claimed = _locked.claimed
_no_key_in_the_environment = _locked._no_key_in_the_environment

PASSWORDS = {"owner@example.test": "made-up-owner-pass", "viewer@example.test": "made-up-view-pass"}
OWNER, VIEWER = PASSWORDS


@pytest.fixture
def app(drive, monkeypatch):
    """A served FinHive with two people, its key on the pretend drive, and quick checks."""
    from finhive_app.container import Container

    monkeypatch.setattr(key_gate, "_DRIVE_CHECK_SECONDS", 0.01)
    monkeypatch.setattr(key_gate, "_IDLE_CHECK_SECONDS", 0.01)
    DatabaseSession.initialize(config.DB_PATH)
    made = Container()
    made.get_key_ring()
    for email, role in ((OWNER, Role.OWNER), (VIEWER, Role.VIEWER)):
        user = made.identity_provider().add_account(email, PASSWORDS[email])
        made.memberships().add(Membership(user, "org-1", "Org", role, True))
    made.shutdown()
    gate = _gate()
    with _client(gate) as client:
        yield SimpleNamespace(gate=gate, client=client, drive=drive)
    gate.close()


def _sign_in(app, email=OWNER):
    got = app.client.post(
        "/api/auth/token", headers=PAGE, json={"email": email, "password": PASSWORDS[email]}
    )
    assert got.status_code == 200, got.text
    return {"Authorization": f"Bearer {got.json()['access_token']}"}


def _state(app):
    return app.client.get("/api/key/state").json()


def _look(app):
    return app.client.post("/api/key/look-again", headers=PAGE).json()


def _until(ready):
    end = time.monotonic() + 5
    while not ready():
        assert time.monotonic() < end, "waited 5 seconds"
        time.sleep(0.01)


def _replug(app):
    app.drive.unplug()
    _until(lambda: not _state(app)["needs_sign_in"])
    app.drive.plug()


def _idle_lock(app, monkeypatch):
    monkeypatch.setattr(key_gate, "IDLE_SECONDS", 0)
    _until(lambda: _state(app)["state"] == "locked")
    monkeypatch.setattr(key_gate, "IDLE_SECONDS", 900)


def _reads(app, who):
    return app.client.get("/api/securities", headers=who).status_code


def test_lock_closes_the_ledger_and_forgets_the_key(app):
    who = _sign_in(app, VIEWER)  # everybody signed in may lock
    assert _state(app)["can_lock"] is True
    ring = weakref.ref(app.gate.container.get_key_ring())
    container = weakref.ref(app.gate.container)

    assert app.client.post("/api/key/lock", headers=who).status_code == 204

    assert _reads(app, who) == 423
    said = _state(app)
    assert (said["state"], said["locked_by"], said["key_there"]) == ("locked", "manual", True)

    def gone():
        gc.collect()
        return ring() is None and container() is None

    _until(gone)
    assert key_provider._active is None


def test_lock_takes_a_sign_in(app):
    for path in ("lock", "lock-down", "activity"):
        assert app.client.post(f"/api/key/{path}").status_code == 401
    assert _state(app)["state"] == "open"


def test_a_drive_that_was_taken_out_and_put_back_opens_without_a_password(app):
    who = _sign_in(app)
    app.client.post("/api/key/lock", headers=who)
    app.drive.unplug()
    _until(lambda: _state(app)["key_there"] is False)
    assert _look(app)["state"] == "locked"
    app.drive.plug()

    assert _look(app)["state"] == "open"

    assert _reads(app, who) == 200
    assert app.client.post("/api/auth/refresh", headers=PAGE).status_code == 200


def test_a_drive_that_stayed_in_ends_every_session(app):
    who, other = _sign_in(app, VIEWER), _sign_in(app)
    app.client.post("/api/key/lock", headers=who)
    assert _state(app)["needs_sign_in"] is True

    assert _look(app)["state"] == "open"

    assert _reads(app, who) == _reads(app, other) == 401
    assert app.client.post("/api/auth/refresh", headers=PAGE).status_code == 401
    assert _reads(app, _sign_in(app)) == 200


def test_the_third_idle_lock_in_a_row_asks_for_a_sign_in_and_that_starts_the_count_again(
    app, monkeypatch
):
    who = _sign_in(app)
    for _ in range(2):
        _idle_lock(app, monkeypatch)
        assert _state(app)["locked_by"] == "idle"
        _replug(app)
        assert _look(app)["state"] == "open"
        assert _reads(app, who) == 200

    _idle_lock(app, monkeypatch)
    app.drive.unplug()
    _until(lambda: _state(app)["key_there"] is False)
    app.drive.plug()
    assert _state(app)["needs_sign_in"] is True
    assert _look(app)["state"] == "open"
    assert _reads(app, who) == 401

    who = _sign_in(app)
    _idle_lock(app, monkeypatch)
    _replug(app)
    _look(app)
    assert _reads(app, who) == 200


def test_somebody_at_the_page_keeps_it_open_and_a_page_that_only_asks_does_not(app, monkeypatch):
    who = _sign_in(app)
    app.gate._last_active = (time.monotonic() - 2000, time.time() - 2000)
    monkeypatch.setattr(app.gate, "lock_if_idle", lambda: False)  # this test asks by hand
    app.client.get("/api/securities", headers=who)
    _state(app)
    assert app.gate.idle_seconds() > 1900

    assert app.client.post("/api/key/activity", headers=who).status_code == 204

    assert app.gate.idle_seconds() < 100


def test_a_pc_that_slept_counts_as_idle(app):
    now = time.monotonic()
    app.gate._last_active = (now, time.time() - 1000)  # the steady clock stood still
    assert app.gate.idle_seconds() > 900


def test_a_request_under_way_is_not_idle(app, monkeypatch):
    monkeypatch.setattr(key_gate, "IDLE_SECONDS", 0)
    monkeypatch.setattr(app.gate, "_answering", 1)
    assert app.gate.lock_if_idle() is False


def test_only_the_owner_locks_down_and_it_always_takes_a_sign_in(app):
    viewer, owner = _sign_in(app, VIEWER), _sign_in(app)
    assert app.client.post("/api/key/lock-down", headers=viewer).status_code == 403

    assert app.client.post("/api/key/lock-down", headers=owner).status_code == 204

    app.drive.unplug()
    _until(lambda: _state(app)["key_there"] is False)
    app.drive.plug()
    said = _state(app)
    assert (said["locked_by"], said["needs_sign_in"]) == ("lockdown", True)
    _look(app)
    assert _reads(app, viewer) == _reads(app, owner) == 401


def test_a_restart_is_not_a_way_around_the_sign_in(app):
    who = _sign_in(app)
    app.client.post("/api/key/lock", headers=who)
    _until(lambda: key_provider._active is None)

    again = _gate()  # FinHive closed and started, the drive still in

    client = _client(again)
    assert client.get("/api/key/state").json()["state"] == "open"
    assert client.get("/api/securities", headers=who).status_code == 401
    again.close()


def test_a_key_with_no_place_of_its_own_cannot_be_locked_away(app, monkeypatch):
    who = _sign_in(app)
    monkeypatch.setattr(key_gate.key_custody, "place_in_use", lambda: False)
    got = app.client.post("/api/key/lock", headers=who)
    assert (got.status_code, got.json()["code"]) == (409, "cannot_lock")
    assert app.client.post("/api/key/lock-down", headers=who).status_code == 409
    assert _state(app)["can_lock"] is False


@pytest.mark.parametrize("damage", ["", "{", '{"reason": "x", "idle_locks": 0}', "[]"])
def test_a_damaged_lock_record_asks_for_a_sign_in(tmp_path, damage):
    (tmp_path / "lock.json").write_text(damage)
    assert LockState(tmp_path).needs_sign_in is True


def test_the_lock_record_holds_no_secret_and_goes_when_it_is_not_needed(tmp_path):
    state = LockState(tmp_path)
    state.locked("idle")
    assert json.loads((tmp_path / "lock.json").read_text()) == {"reason": "idle", "idle_locks": 1}
    state.opened()
    state.signed_in()
    assert not (tmp_path / "lock.json").exists()


# ---- the sign-in key (Q241) -------------------------------------------------------------------


def test_a_copy_of_the_sign_in_folder_cannot_make_a_session(app):
    who = _sign_in(app)
    auth = config.DATA_DIR / "auth"
    text = (auth / "signing.key").read_text()
    assert text.startswith("salt:")
    import jwt

    claims = jwt.decode(who["Authorization"][7:], options={"verify_signature": False})
    for stolen in (bytes.fromhex(text[5:]), text.encode()):
        forged = jwt.encode(claims, stolen, algorithm="HS256")
        assert _reads(app, {"Authorization": f"Bearer {forged}"}) == 401
    assert _reads(app, who) == 200


def test_a_plain_sign_in_key_from_before_is_replaced(tmp_path):
    auth = tmp_path / "auth"
    old = LocalIdentityProvider(auth, lambda: None)
    plain = old._signing_key()
    new = LocalIdentityProvider(auth, lambda: None, derive_key=lambda salt: salt[::-1])

    key = new._signing_key()

    text = (auth / "signing.key").read_text()
    assert text.startswith("salt:") and plain.hex() not in text
    assert key == bytes.fromhex(text[5:])[::-1] != plain


# ---- the advice to make a new key (Q249) -------------------------------------------------------


def test_the_advice_stays_until_the_key_is_replaced(tmp_path):
    key_file = tmp_path / "master_key.key"
    assert key_rotation.new_key_advised(key_file) is False
    key_log.record(tmp_path, "set", 1)
    assert key_rotation.new_key_advised(key_file) is True
    for day, advised in ((date.today() - timedelta(days=1), True), (date.today(), False)):
        key_rotation._save_state(
            key_rotation._state_path(key_file), {"version": 2, "rotated_on": day.isoformat()}
        )
        assert key_rotation.new_key_advised(key_file) is advised


def test_a_restored_key_alone_brings_no_advice(tmp_path):
    key_log.record(tmp_path, "restored", None)
    assert key_rotation.new_key_advised(tmp_path / "master_key.key") is False
