"""A bare bool passed to `find`, `find_many` or `find_one` is an error of the
type checker, not only a `QueryError` at run time (BEANI-2362, 1072 A). The
test runs mypy on a probe file with five wrong calls and expects a
`[call-overload]` error for each."""

import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from tests.support.process import REPOSITORY

pytestmark = pytest.mark.contract

PROBE = textwrap.dedent(
    """
    from beanie import Document


    class Reading(Document):
        value: int = 0


    def probe() -> None:
        Reading.find(True)
        Reading.find_many(False)
        Reading.find_one(True)
        Reading.find().find(True)
        Reading.find_one().find_one(False)
    """
)


def test_a_bool_criterion_is_a_type_error(tmp_path: Path) -> None:
    probe = tmp_path / "probe.py"
    probe.write_text(PROBE)
    done = subprocess.run(
        [sys.executable, "-m", "mypy", str(probe), "--no-incremental"],
        capture_output=True,
        text=True,
        cwd=REPOSITORY,
        check=False,
    )
    assert done.returncode != 0, done.stdout
    errors_by_line = {
        line.split(":")[1]: line
        for line in done.stdout.splitlines()
        if "probe.py" in line and ": error:" in line
    }
    assert set(errors_by_line) == {"10", "11", "12", "13", "14"}, done.stdout
    for line_no in ("10", "11", "12", "13", "14"):
        message = errors_by_line[line_no]
        assert "[call-overload]" in message, message
        assert '"bool"' in message, message
