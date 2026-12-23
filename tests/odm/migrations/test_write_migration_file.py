"""Unit tests for `_write_migration_file` and `beanie migrations new` overwrite protection."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from click.testing import CliRunner

from beanie.executors.cli import cli

pytestmark = pytest.mark.unit


def test_migrations_new_refuses_to_overwrite_an_existing_file_in_the_same_second(
    tmp_path: Path,
) -> None:
    sentinel = "# existing migration content\n"
    now = datetime.now(UTC)
    preexisting: list[Path] = []
    for offset in range(3):
        stamp = (now + timedelta(seconds=offset)).strftime("%Y%m%d%H%M%S")
        candidate = tmp_path / f"{stamp}_add_things.py"
        candidate.write_text(sentinel, encoding="utf-8")
        preexisting.append(candidate)

    result = CliRunner().invoke(
        cli,
        ["migrations", "new", "-n", "add_things", "--out", str(tmp_path)],
    )

    assert result.exit_code == 1, result.output
    assert "exists already" in result.output
    assert "one file per second" in result.output
    for candidate in preexisting:
        assert candidate.read_text(encoding="utf-8") == sentinel
