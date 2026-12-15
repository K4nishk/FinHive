"""Review N2 (lane SYNC): two processes share one approval marker, so a second `clear()` can find
the file already gone between its own `exists()` and `unlink()`. That used to raise
`FileNotFoundError` after the approval had committed, so the user saw an error for an approval
that went through (on Windows a `PermissionError` against an open handle). `clear()` now never
raises for a file that is not there."""
from __future__ import annotations

from pathlib import Path

import loan_manager.infrastructure.recovery.recovery_service as recovery_module
import pytest
from loan_manager.infrastructure.recovery.recovery_service import RecoveryService


@pytest.fixture
def marker(tmp_path, monkeypatch) -> Path:
    path = tmp_path / "approval_recovery.tmp"
    monkeypatch.setattr(recovery_module, "RECOVERY_FILE", path)
    return path


def test_clear_removes_the_marker(marker):
    service = RecoveryService()
    service.write("approve_report", {"report_id": "RPT_1"})
    assert marker.exists()

    service.clear()

    assert not marker.exists()


def test_clear_does_not_raise_when_another_process_removed_the_marker_first(marker, monkeypatch):
    service = RecoveryService()
    service.write("approve_report", {"report_id": "RPT_1"})
    marker.unlink()  # the other process's clear, after our exists() would have said True
    monkeypatch.setattr(Path, "exists", lambda self: True)

    service.clear()  # must not raise FileNotFoundError


def test_clear_with_no_marker_at_all_is_a_no_op(marker):
    RecoveryService().clear()
    assert not marker.exists()
