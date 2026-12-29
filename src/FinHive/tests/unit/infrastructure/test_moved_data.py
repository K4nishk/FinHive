"""The older version's folder and ledger name are brought along once, and nothing is ever lost."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from finhive_app import config
from finhive_app.infrastructure import moved_data, single_instance
from finhive_app.infrastructure.database.session import DatabaseSession
from finhive_app.infrastructure.moved_data import MovedDataError, bring_data
from finhive_app.infrastructure.security import key_provider

pytestmark = pytest.mark.sqlite_only("a ledger file and its folder")


@pytest.fixture
def folders(tmp_path, monkeypatch) -> tuple[Path, Path]:
    """(old, new) data folders, as an update leaves them: the new one has settings and a log."""
    old, app = tmp_path / "src" / moved_data.OLD_APP_FOLDER / "data", tmp_path / "src/FinHive"
    new = app / "data"
    (old / "encryption").mkdir(parents=True)
    (old / "auth").mkdir()
    (old / "logs").mkdir()
    (new / "logs").mkdir(parents=True)
    with closing(sqlite3.connect(old / "loans.db")) as ledger:
        ledger.execute("CREATE TABLE t (x)")
        ledger.execute("INSERT INTO t VALUES (7)")
        ledger.commit()
    (old / "encryption/master_key.key").write_text("old key")
    (old / "auth/accounts.json").write_text("old accounts")
    (old / "settings.json").write_text("old settings")
    (old / "logs/launcher.log").write_text("old log")
    (new / "settings.json").write_text("new settings")
    (new / "logs/launcher.log").write_text("new log")
    monkeypatch.setattr(config, "BASE_DIR", app)
    monkeypatch.setattr(config, "DATA_DIR", new)
    monkeypatch.setattr(config, "DB_PATH", new / "finhive.db")
    monkeypatch.setattr(config, "DEFAULT_DB_PATH", new / "finhive.db")
    monkeypatch.setattr(config, "KEY_FILE", new / "encryption/master_key.key")
    return old, new


def _values(path: Path) -> list:
    with closing(sqlite3.connect(path)) as ledger:
        return [x for (x,) in ledger.execute("SELECT x FROM t ORDER BY x")]


def _files(folder: Path) -> dict[str, bytes]:
    return {
        str(p.relative_to(folder)): p.read_bytes()
        for p in sorted(folder.rglob("*"))
        if p.is_file() and ".open" not in p.parts
    }


def test_ledger_key_and_accounts_come_along_and_no_file_is_written_over(folders):
    old, new = folders
    assert bring_data() is True
    assert _values(new / "finhive.db") == [7]
    assert (new / "encryption/master_key.key").read_text() == "old key"
    assert (new / "auth/accounts.json").read_text() == "old accounts"
    assert (new / "settings.json").read_text() == "new settings"
    assert (new / "settings-from-old-version-1.json").read_text() == "old settings"
    assert (new / "logs/launcher.log").read_text() == "new log"
    assert (new / "logs/launcher-from-old-version-1.log").read_text() == "old log"
    assert _files(old) == {}
    after = _files(new)
    assert bring_data() is False and _files(new) == after  # the next start: nothing to do


@pytest.mark.parametrize("name", ["finhive.db", "encryption/master_key.key", "auth/accounts.json"])
def test_data_in_both_folders_is_refused_and_nothing_changes(folders, name):
    old, new = folders
    (new / name).parent.mkdir(exist_ok=True)
    (new / name).write_text("mine")
    before = _files(old), _files(new)
    with pytest.raises(MovedDataError, match="both the folder of the older version"):
        bring_data()
    assert (_files(old), _files(new)) == before


def test_an_open_older_finhive_is_refused_and_nothing_changes(folders):
    old, new = folders
    slot = single_instance.claim(old)
    before = _files(old), _files(new)
    try:
        with pytest.raises(MovedDataError, match="still open"):
            bring_data()
    finally:
        slot.release()
    assert (_files(old), _files(new)) == before


@pytest.mark.parametrize("done", range(6))
def test_a_move_cut_off_after_any_step_is_finished_by_the_next_start(folders, monkeypatch, done):
    old, new = folders
    everything = sorted(_files(old).values())
    real, count = Path.rename, 0

    def rename(self, target):
        nonlocal count
        if count == done:
            raise PermissionError("in use")
        count += 1
        return real(self, target)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "rename", rename)
        with pytest.raises(PermissionError):
            bring_data()
    with pytest.raises(MovedDataError) if (old / moved_data.MARKER).exists() else _nothing():
        moved_data.refuse_waiting_data()  # a tool run in between makes nothing new

    assert bring_data() is True
    assert _values(new / "finhive.db") == [7] and _files(old) == {}
    kept = list(_files(new).values())
    assert all(content in kept for content in everything if not content.startswith(b"SQLite"))


def _nothing():
    import contextlib

    return contextlib.nullcontext()


def test_the_last_writes_in_the_side_file_are_kept(folders, tmp_path):
    """A FinHive that was killed leaves its last writes in `loans.db-wal`."""
    old, new = folders
    ledger = sqlite3.connect(old / "loans.db")
    ledger.execute("PRAGMA journal_mode=WAL")
    ledger.execute("PRAGMA wal_autocheckpoint=0")
    ledger.execute("INSERT INTO t VALUES (8)")
    ledger.commit()
    copies = {n: (old / n).read_bytes() for n in ("loans.db", "loans.db-wal")}
    ledger.close()
    for name, content in copies.items():
        (old / name).write_bytes(content)
    assert (old / "loans.db-wal").stat().st_size > 0

    bring_data()

    assert _values(new / "finhive.db") == [7, 8]


def test_a_ledger_another_program_is_writing_is_not_renamed(folders, monkeypatch):
    old, new = folders
    other = sqlite3.connect(old / "loans.db", isolation_level=None)
    other.execute("PRAGMA journal_mode=WAL")
    other.execute("INSERT INTO t VALUES (8)")
    other.execute("BEGIN")
    other.execute("SELECT * FROM t").fetchall()  # a reader keeps the side file in use
    other2 = sqlite3.connect(old / "loans.db", isolation_level=None)
    other2.execute("INSERT INTO t VALUES (9)")
    real = sqlite3.connect
    monkeypatch.setattr(sqlite3, "connect", lambda path, timeout=5: real(path, timeout=0.1))
    with pytest.raises(MovedDataError, match="another program"):
        moved_data._rename_ledger(old)
    monkeypatch.undo()
    assert (old / "loans.db").exists() and not (old / "finhive.db").exists()
    other.close()
    other2.close()


def test_two_ledgers_in_one_folder_are_refused(folders):
    _old, new = folders
    (new / "loans.db").write_text("a")
    (new / "finhive.db").write_text("b")
    with pytest.raises(MovedDataError, match="both loans.db and finhive.db"):
        moved_data._rename_ledger(new)


def test_a_setting_that_names_the_old_ledger_is_refused_not_emptied(folders, monkeypatch):
    old, new = folders
    monkeypatch.setattr(config, "DB_PATH", old / "loans.db")
    with pytest.raises(MovedDataError, match="FINHIVE_DB_PATH"):
        bring_data()
    assert _values(old / "loans.db") == [7]


def test_no_tool_makes_an_empty_ledger_or_a_new_key_while_the_old_data_waits(folders):
    _old, new = folders
    with pytest.raises(MovedDataError, match="Start FinHive once"):
        DatabaseSession.initialize()
    with pytest.raises(key_provider.KeyConfigurationError, match="No key was created"):
        key_provider.load_or_create_keys(env={})
    assert not (new / "finhive.db").exists() and not (new / "encryption").exists()


def test_a_new_install_has_nothing_to_move(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "BASE_DIR", tmp_path / "src/FinHive")
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "src/FinHive/data")
    assert bring_data() is False


def test_the_launcher_step_says_what_it_did(folders, capsys):
    assert moved_data.main() == 0
    assert "brought along" in capsys.readouterr().out
    old, _new = folders
    (old / "auth").mkdir()
    (old / "auth/accounts.json").write_text("again")
    assert moved_data.main() == 1
    assert "Nothing was changed" in capsys.readouterr().err
