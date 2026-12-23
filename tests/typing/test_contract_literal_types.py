"""A wrong literal for `keep`, `bounds` and `verbosity` is an error of the type
checker, not only a `QueryError` at run time. The test runs mypy on a probe
file with three wrong calls and expects one error for each. Mutation: widen one
annotation (`bounds: str | Sequence[Any]`) and the test is red."""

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
    from beanie._odm.queries.pipeline import PipelineBuilder


    class Reading(Document):
        value: int = 0


    def probe(pipeline: PipelineBuilder) -> None:
        pipeline.unique("value", keep="nope")  # keep
        pipeline.densify("value", step=1, bounds="nope")  # bounds
        Reading.find().explain("nope")  # verbosity
    """
)


def test_a_wrong_literal_is_three_type_errors(tmp_path: Path) -> None:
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
        if "probe.py" in line and "error:" in line
    }
    assert set(errors_by_line) == {"11", "12", "13"}, done.stdout
    for line_no, expected_arg in (
        ("11", 'Argument "keep"'),
        ("12", 'Argument "bounds"'),
        ("13", "Argument 1"),
    ):
        message = errors_by_line[line_no]
        assert "[arg-type]" in message, message
        assert expected_arg in message, message
        assert "Literal[" in message, message
