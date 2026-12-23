"""Contract tests for the CLI options table in `docs/odm/migrations.md`."""

import re

import click
import pytest

from beanie.executors.migrate import migrate
from tests.support.process import REPOSITORY

pytestmark = pytest.mark.contract

PAGE = (REPOSITORY / "docs" / "odm" / "migrations.md").read_text(
    encoding="utf-8"
)
OPTIONS_SECTION = PAGE.split("## Run migrations", 1)[1].split("Examples:", 1)[
    0
]


def _table_rows() -> list[list[str]]:
    rows: list[list[str]] = []
    for line in OPTIONS_SECTION.splitlines():
        if (
            line.startswith("| ")
            and not line.startswith("| Option")
            and not line.startswith("|---")
        ):
            first_column = line.split("|")[1]
            flags = re.findall(r"`(-{1,2}[A-Za-z0-9_-]+)`", first_column)
            rows.append(flags)
    return rows


def test_options_table_has_no_duplicate_flags_in_any_row() -> None:
    rows = _table_rows()
    assert rows, "No option rows found in docs/odm/migrations.md"
    duplicates = [flags for flags in rows if len(flags) != len(set(flags))]
    assert duplicates == [], (
        f"Repeated flags in docs/odm/migrations.md options table: {duplicates}"
    )


def test_every_documented_option_exists_on_migrations_run() -> None:
    all_command_flags = {
        flag
        for param in migrate.params
        if isinstance(param, click.Option)
        for flag in (*param.opts, *param.secondary_opts)
    }
    documented = {flag for row in _table_rows() for flag in row}
    unknown = documented - all_command_flags
    assert unknown == set(), (
        f"Unknown flags documented in docs/odm/migrations.md: {sorted(unknown)}"
    )


def test_every_visible_migrations_run_option_is_in_the_table() -> None:
    visible_primary = {
        flag
        for param in migrate.params
        if isinstance(param, click.Option) and not param.hidden
        for flag in param.opts
    }
    documented = {flag for row in _table_rows() for flag in row}
    missing = visible_primary - documented
    assert missing == set(), (
        f"Visible CLI options missing from docs/odm/migrations.md: {sorted(missing)}"
    )
