"""Autouse `_redirect_data_paths` fixture (tests/conftest.py) also patches BY-VALUE imports of
config constants in modules that copied them at their own module load (KCH-231 fix cycle 2,
item 3): patching `config.DATA_DIR` alone never reaches `csv_to_sqlite.py`'s already-bound name.
"""

from __future__ import annotations

import loan_manager.config as config
import loan_manager.infrastructure.migrations.csv_to_sqlite as csv_to_sqlite


def test_csv_to_sqlite_data_dir_is_redirected() -> None:
    assert csv_to_sqlite.DATA_DIR == config.DATA_DIR
