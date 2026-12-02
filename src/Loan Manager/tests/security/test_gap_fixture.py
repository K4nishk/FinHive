"""A permanent, deliberate strict xfail: the one open gap the coverage-table checker's own tests
use. Lane K's five real gaps were closed in wave 2 (lane P), so no real gap is left to point at,
and the checker still has to prove that a `test_gap_*` xfail counts only as a labelled open gap
and never as coverage (tests/security/test_owasp_coverage_table.py). Not named in the doc table.
"""

import pytest


@pytest.mark.xfail(strict=True, reason="a fixture for the coverage-table checker; it never passes")
def test_gap_fixture_that_stays_open():
    raise AssertionError("an open gap, on purpose")
