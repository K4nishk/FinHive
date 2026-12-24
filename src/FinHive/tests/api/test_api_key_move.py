"""The key routes: move (owner, password, saved backup) and restore (locked screen).

Lane KEY items 5 to 8 (Q214). Real Container, real local sign-in, throwaway ledger and folders.
"""

from __future__ import annotations

import logging
import threading

import pytest
from finhive_app import config
from finhive_app.infrastructure.security import key_backup, key_location, key_places

from tests.api import test_api_account_passwords as _passwords
from tests.api import test_api_key_locked as _locked
from tests.api.test_api_account_passwords import BOOKKEEPER, OWNER, VIEWER, _auth, _token

stack = _passwords.stack
setup = _locked.setup
drive = _locked.drive
web_dist = _locked.web_dist


@pytest.fixture(autouse=True)
def _no_key_in_the_environment(monkeypatch):
    for name in ("FINHIVE_KEY_VERSION", "FINHIVE_MASTER_KEY_V1", "FINHIVE_MASTER_KEY_V2"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv(config.DATABASE_URL_ENV, raising=False)


@pytest.fixture
def new_place(tmp_path):
    return tmp_path / "pendrive" / "FinHive key"


def _backup(setup) -> tuple[str, list[str]]:
    got = setup.client.post(
        "/api/account/key/backup",
        headers=setup.owner,
        json={"current_password": setup.stack.passwords[OWNER]},
    )
    assert got.status_code == 200, got.text
    words = key_backup.normalise(got.json()["passphrase"]).split(".")
    return got.json()["file_text"], words


def _move(setup, folder, words, password=None, headers=None):
    return setup.client.post(
        "/api/key/move",
        headers=setup.owner if headers is None else headers,
        json={
            "current_password": setup.stack.passwords[OWNER] if password is None else password,
            "folder": str(folder),
            "words": [words[1], words[4]],
        },
    )


def _status(setup) -> dict:
    got = setup.client.get("/api/key", headers=setup.owner)
    assert got.status_code == 200, got.text
    return got.json()


# ---- the move -----------------------------------------------------------------------------------


def test_the_owner_moves_the_key_and_finhive_opens_for_use(setup, new_place, caplog):
    before = _status(setup)
    assert (before["setup_required"], before["movable"], before["saved_place"]) == (
        True,
        True,
        None,
    )
    _text, words = _backup(setup)
    with caplog.at_level(logging.DEBUG, logger="finhive_app"):
        got = _move(setup, new_place, words)

    assert got.status_code == 200, got.text
    assert got.json() == {
        "saved_place": str(new_place),
        "keeps_access_rules": True,
        "old_copy_left": False,
        "offer_rotation": True,
    }
    assert not config.KEY_FILE.exists() and (new_place / "master_key.key").exists()
    assert setup.client.get("/api/securities", headers=setup.owner).status_code == 200
    after = _status(setup)
    assert (after["setup_required"], after["saved_place"]) == (False, str(new_place))
    assert [m["action"] for m in after["moves"]] == ["set"]
    assert after["moves"][0]["user_number"] == 1
    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert "encryption key set by user 1" in logged
    assert str(new_place) not in logged and str(config.KEY_FILE) not in logged
    assert all(word not in logged.split() for word in words)


def test_a_second_move_is_recorded_as_moved(setup, new_place, tmp_path):
    _text, words = _backup(setup)
    assert _move(setup, new_place, words).status_code == 200
    other = tmp_path / "second drive" / "key"
    _text, words = _backup(setup)

    got = _move(setup, other, words)

    assert got.status_code == 200
    assert got.json()["offer_rotation"] is False  # it was already outside FinHive (Q228)

    assert not (new_place / "master_key.key").exists()
    assert [m["action"] for m in _status(setup)["moves"]] == ["moved", "set"]
    assert key_location.load(config.key_location_file()).path == str(other)


def test_a_new_key_made_right_after_the_move_is_kept_at_the_new_place(setup, new_place):
    """Q228: the offer uses "Rotate now", and the old backup no longer covers the key."""
    _text, words = _backup(setup)
    assert _move(setup, new_place, words).status_code == 200
    before = (new_place / "master_key.key").read_text()

    got = setup.client.post("/api/account/key/rotate", headers=setup.owner)

    assert got.status_code == 200, got.text
    assert got.json()["version"] == 2
    assert (new_place / "master_key.key").read_text() != before
    assert not config.KEY_FILE.exists()


def test_the_move_asks_for_the_owners_password_and_counts_the_wrong_ones(setup, new_place):
    _text, words = _backup(setup)
    for _ in range(5):
        got = _move(setup, new_place, words, password="wrong")  # noqa: S106
        assert got.json()["code"] == "wrong_password"

    locked_out = _move(setup, new_place, words)

    assert locked_out.status_code == 429
    assert not new_place.exists() and config.KEY_FILE.exists()


@pytest.mark.parametrize("how", ["no backup", "wrong words"])
def test_the_move_needs_a_saved_backup_and_two_of_its_words(setup, new_place, how):
    words = ["a"] * 6
    if how == "wrong words":
        _backup(setup)

    got = _move(setup, new_place, words)

    assert got.json()["code"] == ("backup_first" if how == "no backup" else "words_wrong")
    assert not new_place.exists() and config.KEY_FILE.exists()


def test_a_folder_inside_finhive_is_refused_without_naming_it(setup):
    _text, words = _backup(setup)
    inside = config.DATA_DIR / "keys"

    moved = _move(setup, inside, words)
    checked = setup.client.post(
        "/api/key/place-check", headers=setup.owner, json={"folder": str(inside)}
    )

    for got in (moved, checked):
        assert got.status_code == 400 and got.json()["code"] == "inside_finhive"
        assert str(config.DATA_DIR) not in got.text
    assert not inside.exists() and config.KEY_FILE.exists()


def test_place_check_says_whether_the_folder_holds_another_key(setup, new_place):
    def check():
        got = setup.client.post(
            "/api/key/place-check", headers=setup.owner, json={"folder": str(new_place)}
        )
        assert got.status_code == 200, got.text
        return got.json()

    assert check() == {"folder": str(new_place), "keeps_access_rules": True, "taken": False}
    new_place.mkdir(parents=True)
    (new_place / "master_key.key").write_text("junk\n", encoding="utf-8")
    assert check()["taken"] is True
    assert not config.key_location_file().exists()


def test_a_folder_this_account_may_not_read_is_a_plain_refusal(
    setup, new_place, monkeypatch
):
    from finhive_app.infrastructure.security.key_store import FolderKeyStore

    def denied(_store):
        raise PermissionError(13, "denied", str(new_place))

    monkeypatch.setattr(FolderKeyStore, "exists", denied)

    got = setup.client.post(
        "/api/key/place-check", headers=setup.owner, json={"folder": str(new_place)}
    )

    assert got.status_code == 503 and got.json()["code"] == "not_saved"
    assert str(new_place) not in got.text


def test_a_key_from_the_environment_is_not_moved(setup, new_place, monkeypatch):
    _text, words = _backup(setup)
    monkeypatch.setenv("FINHIVE_KEY_VERSION", "1")

    got = _move(setup, new_place, words)

    assert got.status_code == 409 and got.json()["code"] == "key_not_movable"
    assert _status(setup)["movable"] is False


def test_another_sign_in_provider_cannot_move_the_key(setup, new_place, monkeypatch):
    from finhive_app.api.routers import key as key_routes

    monkeypatch.setattr(key_routes, "_local", lambda container: None)

    got = _move(setup, new_place, ["a"] * 6)

    assert got.status_code == 409
    assert not new_place.exists()


@pytest.mark.parametrize("email", [BOOKKEEPER, VIEWER])
@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("GET", "/api/key", None),
        ("GET", "/api/key/places", None),
        ("POST", "/api/key/place-check", {"folder": "/x"}),
        (
            "POST",
            "/api/key/move",
            {"current_password": "x", "folder": "/x", "words": ["a", "b"]},
        ),
    ],
)
def test_only_the_owner_sees_places_or_moves_the_key(setup, email, method, path, body):
    headers = _auth(_token(setup.stack, email))
    # past the setup gate, so the route itself answers
    setup.client.app.setup_required = lambda: False

    got = setup.client.request(method, path, headers=headers, json=body)

    assert got.status_code == 403, got.text


def test_the_owner_is_offered_the_drives(setup, monkeypatch):
    place = key_places.Place("E:\\FinHive key", "E: KINGSTON", "removable", False)
    monkeypatch.setattr(key_places, "list_places", lambda: [place])

    got = setup.client.get("/api/key/places", headers=setup.owner)

    assert got.json() == {
        "places": [
            {
                "folder": "E:\\FinHive key",
                "label": "E: KINGSTON",
                "kind": "removable",
                "keeps_access_rules": False,
            }
        ]
    }


# ---- restore, on the locked screen --------------------------------------------------------------

CHEAP = {"time_cost": 1, "memory_kib": 64, "parallelism": 1}
WORDS = "alpha.bravo.charlie.delta.echo.foxtrot"


@pytest.fixture
def lost(drive, tmp_path, claimed):
    """A locked FinHive whose drive is gone for good, and the backup file the owner saved."""
    from finhive_app.infrastructure.security.key_store import FolderKeyStore

    text = key_backup.export_backup(FolderKeyStore(drive.folder).read(), WORDS, CHEAP)
    drive.unplug()
    gate = _locked._gate()
    client = _locked._client(gate)
    yield {"client": client, "gate": gate, "text": text, "new": tmp_path / "new drive" / "key"}
    gate.close()


claimed = _locked.claimed


def _restore(lost, **over):
    body = {"backup": lost["text"], "words": WORDS, "folder": str(lost["new"])} | over
    return lost["client"].post("/api/key/restore", headers=_locked.PAGE, json=body)


def test_a_restore_opens_finhive_with_the_key_at_the_new_place(lost, caplog, tmp_path):
    with caplog.at_level(logging.DEBUG, logger="finhive_app"):
        got = _restore(lost)

    assert got.status_code == 200, got.text
    assert got.json() == {"state": "open", "reason": None, "saved_place": None}
    assert lost["client"].get("/api/securities").status_code == 401  # the real app now
    assert (lost["new"] / "master_key.key").exists()
    from finhive_app.infrastructure.security import key_log

    assert [(m.action, m.user_number) for m in key_log.read(config.KEY_FILE.parent)] == [
        ("restored", None)
    ]
    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert str(tmp_path) not in logged and "alpha" not in logged


@pytest.mark.parametrize(
    ("over", "code"),
    [
        ({"words": "a b c d e f"}, "wrong_words"),
        ({"backup": "{}"}, "not_a_backup"),
        ({"folder": "relative/folder"}, "not_a_folder_path"),
    ],
)
def test_a_restore_that_is_refused_stays_locked(lost, over, code, tmp_path):
    got = _restore(lost, **over)

    assert got.status_code == 400 and got.json()["code"] == code
    assert str(tmp_path) not in got.text
    assert lost["client"].get("/api/securities").status_code == 423
    assert not lost["new"].exists()


def test_restore_tries_are_limited_like_sign_in(lost):
    for _ in range(5):
        assert _restore(lost, words="a b c d e f").status_code == 400

    sixth = _restore(lost)  # even with the right words

    assert sixth.status_code == 429 and sixth.headers["retry-after"].isdigit()
    assert not lost["new"].exists()


def test_a_drive_that_cannot_be_written_does_not_use_up_a_try(lost, monkeypatch):
    from finhive_app.infrastructure.security.key_store import FolderKeyStore

    def full(_store, _values):
        raise OSError(28, "full")

    monkeypatch.setattr(FolderKeyStore, "write", full)
    for _ in range(6):
        assert _restore(lost).json()["code"] == "not_saved"


def test_two_restores_at_once_make_one_copy_of_the_key(lost, monkeypatch, tmp_path):
    from finhive_app.infrastructure.security import key_move

    real = key_move.restore
    first_in, second_done = threading.Event(), threading.Event()
    calls: list[int] = []

    def slow_first(**kwargs):
        calls.append(1)
        if len(calls) == 1:
            first_in.set()
            second_done.wait(2)  # the second cannot finish while the first holds the lock
        real(**kwargs)

    monkeypatch.setattr(key_move, "restore", slow_first)
    other = tmp_path / "a second place" / "key"
    answers: dict[str, int] = {}
    with lost["client"] as client:  # one event loop for both requests

        def send(name, folder):
            body = {"backup": lost["text"], "words": WORDS, "folder": str(folder)}
            got = client.post("/api/key/restore", headers=_locked.PAGE, json=body)
            answers[name] = got.status_code

        first = threading.Thread(target=send, args=("first", lost["new"]))
        first.start()
        assert first_in.wait(5)
        send("second", other)
        second_done.set()
        first.join(15)

    assert answers == {"first": 200, "second": 409}
    assert not other.exists()


@pytest.mark.parametrize("path", ["/api/key/restore", "/api/key/restore/places"])
def test_the_restore_routes_answer_only_this_page(lost, path):
    method = "GET" if path.endswith("places") else "POST"
    body = None if method == "GET" else {"backup": "x", "words": "x", "folder": "/x"}

    got = lost["client"].request(method, path, json=body)

    assert got.status_code == 403


def test_the_locked_screen_is_offered_the_drives(lost, monkeypatch):
    place = key_places.Place("/Volumes/STICK/FinHive key", "STICK", "removable", True)
    monkeypatch.setattr(key_places, "list_places", lambda: [place])

    got = lost["client"].get("/api/key/restore/places", headers=_locked.PAGE)

    assert got.json()["places"][0]["label"] == "STICK"


def test_an_open_finhive_has_no_restore_route(setup):
    got = setup.client.post(
        "/api/key/restore",
        headers={**setup.owner, **_locked.PAGE},
        json={"backup": "x", "words": "x", "folder": "/x"},
    )

    assert got.status_code in (404, 405)
