"""A read query used as its result (a `for` loop, `len()`, an index) is an
error of the type checker, not only a `QueryError` at run time (BT-263,
U3b-005). The test runs mypy on a probe file and expects an error on each of
the wrong lines."""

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
        for one in Reading.find():
            pass
        len(Reading.find())
        Reading.find()[0]
        for two in Reading.find_one():
            pass
        len(Reading.find_one())
        Reading.find_one()[0]
        for three in Reading.aggregate([]):
            pass
        len(Reading.aggregate([]))
        Reading.aggregate([])[0]
    """
)

WRONG_LINES = {
    "10": "has no attribute",
    "12": '"Sized"',
    "13": "not indexable",
    "14": "has no attribute",
    "16": '"Sized"',
    "17": "not indexable",
    "18": "has no attribute",
    "20": '"Sized"',
    "21": "not indexable",
}


def test_a_read_query_used_as_its_result_is_a_type_error(
    tmp_path: Path,
) -> None:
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
    assert set(errors_by_line) == set(WRONG_LINES), done.stdout
    for line_no, words in WRONG_LINES.items():
        assert words in errors_by_line[line_no], errors_by_line[line_no]
