"""BEANI-2348 S6: the format of the sensitive-field report is the enum
`ReportFormat`; the command builds its option from it."""

from __future__ import annotations

from typing import Any

import pytest
from click.testing import CliRunner

from beanie.exceptions import UsageError
from beanie.executors.cli import cli
from beanie.platform.introspection import ReportFormat, render_report

pytestmark = pytest.mark.unit


def test_the_members_and_their_words() -> None:
    assert [(m.name, m.value) for m in ReportFormat] == [
        ("TABLE", "table"),
        ("JSON", "json"),
        ("CSV", "csv"),
    ]


@pytest.mark.parametrize(
    "format, expected",
    [
        (ReportFormat.TABLE, "No sensitive fields.\n"),
        (ReportFormat.JSON, "[]\n"),
        (ReportFormat.CSV, "model,field,label,encrypted\n"),
    ],
)
def test_every_member_renders_an_empty_report(
    format: ReportFormat, expected: str
) -> None:
    assert render_report([], format) == expected


@pytest.mark.parametrize("bad", ["table", "json", "csv", "xml", None, 1])
def test_render_report_refuses_non_enum_values_with_a_hint(bad: Any) -> None:
    with pytest.raises(UsageError) as caught:
        render_report([], bad)
    assert caught.value.beanie_hint is not None
    for member in (
        "ReportFormat.TABLE",
        "ReportFormat.JSON",
        "ReportFormat.CSV",
    ):
        assert member in caught.value.beanie_hint


def test_the_default_is_the_table() -> None:
    assert render_report([]) == render_report([], ReportFormat.TABLE)
    assert render_report([]) == "No sensitive fields.\n"


def test_the_command_lists_the_words_of_the_enum_and_refuses_others() -> None:
    help_text = CliRunner().invoke(cli, ["sensitive", "--help"]).output
    assert "table|json|csv" in help_text.replace(" ", "")
    bad = CliRunner().invoke(
        cli, ["sensitive", "--models", "x", "--format", "xml"]
    )
    assert bad.exit_code == 2
    assert "xml" in bad.output
