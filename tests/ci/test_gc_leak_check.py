"""A client that a test leaves open still fails the run (BEANI-2001). The
conftest collects garbage so that an unclosed client is reported instead of
being freed silently; the check must survive any change of WHEN it collects."""

import re

from tests.ci.gc_run import LEAKING_MODULE, run_session

CLEAN = """
def test_clean():
    pass
"""


def test_a_client_left_open_in_a_test_fails_the_run(tmp_path):
    output, code, _seen = run_session(
        tmp_path / "leak", {"test_leak.py": LEAKING_MODULE}
    )
    assert code != 0
    assert "AsyncMongoClient" in output
    # reported once, on a test of the module (as a failure or a teardown error)
    assert re.search(r"\b1 (failed|error)", output), output


def test_a_run_without_a_leaked_client_passes(tmp_path):
    output, code, _seen = run_session(
        tmp_path / "clean", {"test_clean.py": CLEAN}
    )
    assert code == 0
    assert "1 passed" in output
