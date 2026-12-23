"""A process that holds the FinHive slot, as any FinHive process does, and then waits, for
`test_single_instance_processes.py` (lane W-ACCT, Q160).

usage: python _slot_holder_child.py <ready file> <stop file>
It writes the ready file once it holds the slot, then waits for the stop file (or to be killed).
A refused claim raises, so the process exits 1.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

from loan_manager.infrastructure import single_instance

ready, stop = Path(sys.argv[1]), Path(sys.argv[2])
single_instance.claim_for_process()
ready.write_text("held")
deadline = time.monotonic() + 120
while not stop.exists() and time.monotonic() < deadline:
    time.sleep(0.02)
