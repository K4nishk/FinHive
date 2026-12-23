"""OpenTelemetry must be installed in CI. Locally a missing install skips; in CI
(the CI variable set) it is a failure, so a missing pin cannot hide these tests."""

from __future__ import annotations

import importlib
import os

import pytest


def require_module(name: str) -> None:
    if os.environ.get("CI"):
        importlib.import_module(name)  # ImportError fails the test run
    else:
        pytest.importorskip(name)
