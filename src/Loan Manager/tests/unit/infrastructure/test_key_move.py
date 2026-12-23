"""Moving and restoring the key (lane KEY items 5 and 6; Q214).

The rule: a failure at any step leaves the old key working. Every step is failed in turn, once
with an error and once by the process stopping there. Keys are made up; folders are under
`tmp_path`.
"""

from __future__ import annotations

import base64

import pytest
from loan_manager.infrastructure.security import (
    key_backup,
    key_location,
    key_log,
    key_move,
    key_store,
)
from loan_manager.infrastructure.security.key_provider import load_or_create_keys
from loan_manager.infrastructure.security.key_store import (
    FolderKeyStore,
    KeyDamagedError,
    LocalKeyFile,
)

from tests.unit.infrastructure.test_key_rotation import _Ledger

WORDS = "alpha.bravo.charlie.delta.echo.foxtrot"
_EXTRA = base64.b64encode(b"\x07" * 32).decode("ascii")
CHEAP = {"time_cost": 1, "memory_kib": 64, "parallelism": 1}


@pytest.fixture(autouse=True)
def _no_key_in_the_environment(monkeypatch):
    for name in ("FINHIVE_KEY_VERSION", "FINHIVE_MASTER_KEY_V1", "FINHIVE_DATABASE_URL"):
        monkeypatch.delenv(name, raising=False)


class World:
    def __init__(self, tmp_path, *, start: str) -> None:
        self.ledger = _Ledger(tmp_path)
        self.location = tmp_path / "data" / "key_location.json"
        self.new = tmp_path / "driveB" / "FinHive key"
        if start == "data folder":
            self.source = LocalKeyFile(self.ledger.key_file)
            self.old_file = self.ledger.key_file
        else:
            folder = tmp_path / "driveA" / "FinHive key"
            self.source = FolderKeyStore(folder)
            self.source.write(LocalKeyFile(self.ledger.key_file).read())
            key_location.save(self.location, key_location.KeyLocation("folder", str(folder)))
            self.ledger.key_file.unlink()
            self.old_file = self.source.path
        self.old_key = self.old_file.read_bytes()
        self.old_location = self.location.read_bytes() if self.location.exists() else None

    def move(self):
        return key_move.move(
            source=self.source,
            folder=str(self.new),
            ring=self.ledger.ring,
            location_file=self.location,
            dbs=[self.ledger.db],
        )

    def next_start(self):
        """What FinHive does at its next start: it reads the key from wherever it is saved."""
        return load_or_create_keys(
            env={},
            key_file=self.ledger.key_file,
            db_paths=[self.ledger.db],
            location_file=self.location,
        )


@pytest.fixture(params=["data folder", "a drive"])
def world(request, tmp_path):
    made = World(tmp_path, start=request.param)
    yield made
    made.ledger.close()


def test_a_move_leaves_one_copy_at_the_new_place_only(world, tmp_path):
    assert world.move() == key_move.Moved(old_copy_left=False)

    assert list(tmp_path.rglob("master_key*")) == [world.new / "master_key.key"]
    assert key_location.load(world.location).path == str(world.new)
    assert world.next_start().key_data() == world.ledger.ring.key_data()


class Stop(BaseException):
    """The process stopped here: nothing after this point runs, the undo included."""


def _break(monkeypatch, step: str, world, error) -> None:
    real_write, real_read = FolderKeyStore.write, FolderKeyStore.read
    real_save = key_location.save
    new = str(world.new)

    def is_new(store) -> bool:
        return str(store.folder) == str(FolderKeyStore(new).folder)

    written: list[int] = []

    def fail(*_args, **_kwargs):
        raise error

    if step == "write":

        def write(store, values):
            if not is_new(store):
                return real_write(store, values)
            raise error

        monkeypatch.setattr(FolderKeyStore, "write", write)
    elif step in ("read back", "read back differs"):

        def write(store, values):
            real_write(store, values)
            written.append(1)

        def read(store):
            if is_new(store) and written:
                if step == "read back":
                    raise error
                # a readable key that is not the one written
                return {**real_read(store), "FINHIVE_MASTER_KEY_V2": _EXTRA}
            return real_read(store)

        monkeypatch.setattr(FolderKeyStore, "write", write)
        monkeypatch.setattr(FolderKeyStore, "read", read)
    elif step == "prove":
        monkeypatch.setattr(key_move, "_verify_reads", fail)
    elif step == "save the place":
        monkeypatch.setattr(key_location, "save", fail)
    elif step == "place saved, then not readable":

        def save(file, location):
            real_save(file, location)
            monkeypatch.setattr(key_location, "load", fail)

        monkeypatch.setattr(key_location, "save", save)


STEPS = {  # step: the code the owner is told
    "write": "not_saved",
    "read back": "not_saved",
    "read back differs": "not_proven",
    "prove": "not_proven",
    "save the place": "location_not_saved",
    "place saved, then not readable": "location_not_saved",
}
_ERRORS = {
    "prove": key_move.KeyConfigurationError("cannot read"),
    "save the place": OSError(28, "full"),
    "place saved, then not readable": KeyDamagedError(),
}


@pytest.mark.parametrize("step", STEPS)
def test_a_failure_at_any_step_leaves_the_old_key_working(world, monkeypatch, step):
    _break(monkeypatch, step, world, _ERRORS.get(step, OSError(5, "drive gone")))

    with pytest.raises(key_move.MoveRefused) as caught:
        world.move()
    monkeypatch.undo()

    assert caught.value.code == STEPS[step]
    assert world.old_file.read_bytes() == world.old_key
    saved = world.location.read_bytes() if world.location.exists() else None
    assert saved == world.old_location
    assert not (world.new / "master_key.key").exists()  # the half-made copy is taken back
    assert world.next_start().key_data() == world.ledger.ring.key_data()


@pytest.mark.parametrize("step", [s for s in STEPS if s != "read back differs"])
def test_a_process_stopped_at_any_step_leaves_a_working_key(world, monkeypatch, step):
    _break(monkeypatch, step, world, Stop())

    with pytest.raises(Stop):
        world.move()
    monkeypatch.undo()

    assert world.next_start().key_data() == world.ledger.ring.key_data()


def test_a_process_stopped_before_the_old_copy_is_removed_is_finished_at_the_next_start(
    world, monkeypatch, tmp_path
):
    def stop(_self):
        raise Stop

    monkeypatch.setattr(type(world.source), "delete", stop)
    with pytest.raises(Stop):
        world.move()
    monkeypatch.undo()

    assert world.next_start().key_data() == world.ledger.ring.key_data()
    assert key_location.load(world.location).path == str(world.new)
    if world.old_file == world.ledger.key_file:  # the data folder's copy goes by itself
        assert not world.old_file.exists()


def test_an_old_copy_that_cannot_be_removed_is_reported_and_the_new_place_kept(
    world, monkeypatch
):
    def refuse(_self):
        raise OSError(13, "read only drive")

    monkeypatch.setattr(type(world.source), "delete", refuse)

    assert world.move() == key_move.Moved(old_copy_left=True)
    assert key_location.load(world.location).path == str(world.new)
    assert world.old_file.exists()


@pytest.mark.parametrize("there", ["another key", "a damaged file"])
def test_a_folder_that_holds_another_key_is_never_written_over(world, there):
    if there == "another key":
        other = base64.b64encode(b"\x09" * 32).decode("ascii")
        FolderKeyStore(world.new).write(
            {"FINHIVE_KEY_VERSION": "1", "FINHIVE_MASTER_KEY_V1": other}
        )
    else:
        world.new.mkdir(parents=True)
        (world.new / key_store.KEY_FILE_NAME).write_text("junk\n", encoding="utf-8")
    before = (world.new / key_store.KEY_FILE_NAME).read_bytes()

    with pytest.raises(key_move.MoveRefused, match="key_already_there"):
        world.move()

    assert (world.new / key_store.KEY_FILE_NAME).read_bytes() == before
    assert world.old_file.read_bytes() == world.old_key


def test_a_copy_of_this_key_already_there_is_taken_over_and_kept_on_a_failure(
    world, monkeypatch
):
    FolderKeyStore(world.new).write(world.source.read())
    _break(monkeypatch, "save the place", world, OSError(28, "full"))

    with pytest.raises(key_move.MoveRefused):
        world.move()

    assert (world.new / key_store.KEY_FILE_NAME).exists()  # it was there before: not ours


def test_moving_into_the_folder_it_is_already_in_is_refused(tmp_path):
    world = World(tmp_path, start="a drive")
    world.new = world.source.folder
    try:
        with pytest.raises(key_move.MoveRefused, match="same_place"):
            world.move()
        assert world.old_file.read_bytes() == world.old_key
    finally:
        world.ledger.close()


def test_a_move_from_a_drive_that_is_out_writes_nothing(tmp_path):
    world = World(tmp_path, start="a drive")
    world.old_file.unlink()
    try:
        with pytest.raises(key_move.MoveRefused, match="key_not_there"):
            world.move()
        assert not world.new.exists()
    finally:
        world.ledger.close()


# ---- the backup the owner saves first -----------------------------------------------------------

KEY = {"FINHIVE_KEY_VERSION": "1", "FINHIVE_MASTER_KEY_V1": "made-up"}


def _proof(clock=lambda: 0.0):
    proof = key_move.BackupProof(clock)
    proof.made("owner", KEY, WORDS)
    return proof


def test_words_two_and_five_of_the_saved_backup_are_accepted():
    _proof().check("owner", KEY, [" Bravo ", "ECHO"])


def _refusal(proof, typed=("bravo", "echo"), user="owner", key=KEY) -> str:
    with pytest.raises(key_move.MoveRefused) as caught:
        proof.check(user, key, list(typed))
    return caught.value.code


def test_the_words_of_another_place_in_the_backup_are_refused():
    assert _refusal(_proof(), ("echo", "bravo")) == "words_wrong"


@pytest.mark.parametrize(
    "case", ["no backup", "another owner", "the key changed since", "half an hour later"]
)
def test_a_move_needs_a_fresh_backup_of_this_key(case):
    now = [0.0]
    proof = _proof(lambda: now[0])
    kwargs = {}
    if case == "no backup":
        proof = key_move.BackupProof()
    elif case == "another owner":
        kwargs["user"] = "bookkeeper"
    elif case == "the key changed since":
        kwargs["key"] = {**KEY, "FINHIVE_KEY_VERSION": "2"}
    else:
        now[0] = key_move.PROOF_SECONDS + 1

    assert _refusal(proof, **kwargs) == "backup_first"


def test_five_wrong_tries_drop_the_backup():
    proof = _proof()
    for _ in range(key_move.PROOF_TRIES):
        assert _refusal(proof, ("no", "no")) == "words_wrong"

    assert _refusal(proof) == "backup_first"


# ---- a lost drive -------------------------------------------------------------------------------


@pytest.fixture
def lost(tmp_path):
    world = World(tmp_path, start="a drive")
    world.backup = key_backup.export_backup(world.source.read(), WORDS, CHEAP)
    world.old_file.unlink()

    def restore(text=None, words=WORDS):
        key_move.restore(
            backup_text=world.backup if text is None else text,
            words=words,
            folder=str(world.new),
            location_file=world.location,
            dbs=[world.ledger.db],
        )

    world.restore = restore
    yield world
    world.ledger.close()


def test_the_backup_and_its_words_put_the_key_at_a_new_place(lost):
    lost.restore(words=WORDS.replace(".", "  ").upper())

    assert key_location.load(lost.location).path == str(lost.new)
    assert lost.next_start().key_data() == lost.ledger.ring.key_data()
    assert not lost.ledger.key_file.exists()


@pytest.mark.parametrize(
    ("what", "code"),
    [
        ("wrong words", "wrong_words"),
        ("not a backup", "not_a_backup"),
        ("a backup with no key in it", "not_a_backup"),
        ("another ledger's backup", "does_not_open_ledger"),
    ],
)
def test_a_restore_that_cannot_open_this_ledger_changes_nothing(lost, what, code):
    other = base64.b64encode(b"\x09" * 32).decode("ascii")
    kwargs = {
        "wrong words": {"words": "a b c d e f"},
        "not a backup": {"text": "{}"},
        "a backup with no key in it": {
            "text": key_backup.export_backup({"FINHIVE_KEY_VERSION": "1"}, WORDS, CHEAP)
        },
        "another ledger's backup": {
            "text": key_backup.export_backup(
                {"FINHIVE_KEY_VERSION": "1", "FINHIVE_MASTER_KEY_V1": other}, WORDS, CHEAP
            )
        },
    }[what]

    with pytest.raises(key_move.MoveRefused) as caught:
        lost.restore(**kwargs)

    assert caught.value.code == code
    assert lost.location.read_bytes() == lost.old_location
    assert not lost.new.exists()


# ---- the record of who --------------------------------------------------------------------------


def test_the_record_keeps_who_and_when_newest_first_and_no_path(tmp_path, caplog):
    folder = tmp_path / "encryption"
    key_log.record(folder, "set", 1)
    key_log.record(folder, "moved", 1)
    key_log.record(folder, "restored", None)

    moves = key_log.read(folder)

    assert [(m.action, m.user_number) for m in moves] == [
        ("restored", None),
        ("moved", 1),
        ("set", 1),
    ]
    assert str(tmp_path) not in (folder / key_log.FILE_NAME).read_text(encoding="utf-8")
    assert "encryption key moved by user 1" in caplog.text
    assert str(tmp_path) not in caplog.text


def test_the_record_is_short_and_never_stops_a_move(tmp_path, caplog):
    folder = tmp_path / "encryption"
    for number in range(key_log.KEPT + 3):
        key_log.record(folder, "moved", number)
    assert len(key_log.read(folder)) == key_log.KEPT

    (folder / key_log.FILE_NAME).write_text("not json", encoding="utf-8")
    assert key_log.read(folder) == []
    blocked = tmp_path / "a-file"
    blocked.write_text("", encoding="utf-8")
    key_log.record(blocked, "moved", 1)  # cannot be written: logged, not raised

    assert "could not be written" in caplog.text
    assert str(tmp_path) not in caplog.text
