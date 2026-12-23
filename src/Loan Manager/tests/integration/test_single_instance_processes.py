"""Lane W-ACCT, decision Q160 (reverses Q125's "may run together"): one FinHive process at a time.

Real interpreters on one data folder, nothing mocked in the process under test:

- the web service is the real `python -m loan_manager.web_service`;
- another FinHive that holds the slot but serves no port (a command-line tool, or a service
  that is still starting) is `_slot_holder_child.py`, which claims the slot and waits.

The service runs as a launcher self-check (`FINHIVE_SELFCHECK=1`), so it serves on a free port,
never the real 8765, and a second service has no port to probe: it is refused outright.
Windows is not run here (rule 7); its lock branch is faked in `tests/unit/test_single_instance.py`.
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

APP_ROOT = Path(__file__).resolve().parents[2]  # src/Loan Manager
HOLDER = Path(__file__).with_name("_slot_holder_child.py")
SENTENCE = "FinHive is already open."

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="SIGINT stop of the service child")


def _env(tmp_path: Path) -> dict[str, str]:
    env = {
        **os.environ,
        "PYTHONPATH": str(APP_ROOT),
        "FINHIVE_DATA_DIR": str(tmp_path / "data"),
        "FINHIVE_SPEND_DIR": str(tmp_path / "spend"),
        "FINHIVE_SELFCHECK": "1",
        "PYTHONUNBUFFERED": "1",  # the service's "running" line reaches the pipe at once
    }
    if "FINHIVE_DATABASE_URL" not in env:  # a Postgres run keeps the key conftest set for it
        for name in [n for n in env if n.startswith("FINHIVE_MASTER_KEY_V")]:
            env.pop(name)
        env.pop("FINHIVE_KEY_VERSION", None)
    env.pop("FINHIVE_DB_PATH", None)
    return env


def _ledger(tmp_path: Path) -> Path:
    return tmp_path / "data" / "loans.db"


def _fingerprint(tmp_path: Path) -> dict[str, tuple[int, int] | None]:
    """Size and modification time of the ledger and its WAL/SHM files, and the key file."""
    data = tmp_path / "data"
    paths = [data / f"loans.db{s}" for s in ("", "-wal", "-shm")]
    paths.append(data / "encryption" / "master_key.key")
    out: dict[str, tuple[int, int] | None] = {}
    for p in paths:
        out[p.name] = (p.stat().st_size, p.stat().st_mtime_ns) if p.exists() else None
    return out


def _slots(tmp_path: Path) -> list[str]:
    return sorted(p.name for p in (tmp_path / "data" / ".open").glob("slot-*.lock"))


class _Service:
    """The real web service in its own interpreter, until it says it is running."""

    def __init__(self, tmp_path: Path) -> None:
        self.child = subprocess.Popen(  # noqa: S603 - our own interpreter and module
            [sys.executable, "-m", "loan_manager.web_service"],
            env=_env(tmp_path),
            cwd=APP_ROOT,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self.running = threading.Event()
        self.lines: list[str] = []

        def read() -> None:  # a thread, so a silent child can never block the test
            assert self.child.stdout is not None
            for line in self.child.stdout:
                self.lines.append(line)
                if "FinHive Web is running" in line:
                    self.running.set()

        threading.Thread(target=read, daemon=True).start()
        deadline = time.monotonic() + 90
        while not self.running.wait(0.1) and self.child.poll() is None:
            if time.monotonic() > deadline:
                break
        if not self.running.is_set():
            self.child.kill()
            _out, err = self.child.communicate()
            pytest.fail(f"the service never said it was running: {self.lines} {err[-2000:]}")

    def stop(self) -> int:
        self.child.send_signal(signal.SIGINT)  # Ctrl+C: uvicorn stops gracefully
        try:
            self.child.wait(timeout=60)
        except subprocess.TimeoutExpired:
            self.child.kill()
            self.child.wait()
        return self.child.returncode


class _Holder:
    """Another FinHive that is already open: it holds the slot and waits."""

    def __init__(self, tmp_path: Path, name: str = "holder") -> None:
        self.ready = tmp_path / f"{name}.ready"
        self.stop_file = tmp_path / f"{name}.stop"
        self.child = subprocess.Popen(  # noqa: S603 - our own interpreter and test script
            [sys.executable, str(HOLDER), str(self.ready), str(self.stop_file)],
            env=_env(tmp_path),
            cwd=APP_ROOT,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        deadline = time.monotonic() + 60
        while not self.ready.exists():
            assert self.child.poll() is None, self.child.communicate()[1][-2000:]
            assert time.monotonic() < deadline, "the holder never held its slot"
            time.sleep(0.02)

    def stop(self) -> None:
        self.stop_file.write_text("stop")
        self.child.communicate(timeout=30)

    def crash(self) -> None:
        self.child.send_signal(signal.SIGKILL)  # no clean-up runs: the slot file stays
        self.child.communicate(timeout=30)


def _run(tmp_path: Path, *argv: str) -> subprocess.CompletedProcess:
    return subprocess.run(  # noqa: S603 - our own interpreter
        [sys.executable, *argv],
        env=_env(tmp_path),
        cwd=APP_ROOT,
        capture_output=True,
        text=True,
        timeout=120,
    )


def _service_once(tmp_path: Path) -> subprocess.CompletedProcess:
    return _run(tmp_path, "-m", "loan_manager.web_service")


def test_another_holder_first_then_the_service_says_already_open_and_quits_untouched(tmp_path):
    other = _Holder(tmp_path)
    try:
        service = _service_once(tmp_path)

        assert service.returncode == 1, service.stderr[-2000:]
        assert SENTENCE in service.stderr
        assert "start FinHive Web again" in service.stderr
        assert not _ledger(tmp_path).exists()  # it never opened the ledger
        assert _fingerprint(tmp_path)["master_key.key"] is None  # nor made a key
    finally:
        other.stop()


def test_a_second_service_quits_the_same_way(tmp_path):
    first = _Service(tmp_path)
    try:
        before = _fingerprint(tmp_path)
        second = _service_once(tmp_path)
        assert second.returncode == 1, second.stderr[-2000:]
        assert SENTENCE in second.stderr
        assert _fingerprint(tmp_path) == before
    finally:
        assert first.stop() == 0


def test_a_crashed_holders_slot_does_not_block_the_next_start(tmp_path):
    crashed = _Holder(tmp_path, "crashed")
    left = _slots(tmp_path)
    crashed.crash()
    assert _slots(tmp_path) == left and len(left) == 1  # the stale file is still there

    service = _Service(tmp_path)  # starts: the stale slot is no longer locked
    try:
        assert left[0] not in _slots(tmp_path)  # cleared, and the service holds its own
        assert len(_slots(tmp_path)) == 1
    finally:
        assert service.stop() == 0


def test_after_the_service_stops_another_finhive_can_start(tmp_path):
    _Service(tmp_path).stop()
    after = _Holder(tmp_path, "after")  # the claim now succeeds
    after.stop()
    assert after.child.returncode == 0
