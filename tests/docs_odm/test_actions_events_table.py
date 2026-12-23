"""BEANI-504 and BEANI-506: the events table of docs/odm/actions.md lists every
event of `beanie.actions`, and the table of methods names the events of
restore() (decision 568 B)."""

import re

import beanie.actions as actions
from beanie._odm.actions import EventTypes
from tests.support.process import REPOSITORY

PAGE = REPOSITORY / "docs" / "odm" / "actions.md"


def section(title: str) -> str:
    text = PAGE.read_text(encoding="utf-8")
    start = text.index(f"## {title}")
    end = text.find("\n## ", start + 1)
    return text[start : end if end != -1 else len(text)]


def event_names() -> set[str]:
    return {
        name
        for name in actions.__all__
        if isinstance(getattr(actions, name), EventTypes)
    }


def test_the_events_table_lists_every_event_of_the_module():
    table = section("Events").split("All names are in")[0]
    rows = re.findall(r"^\| [^|]+ \| `(\w+)` \|$", table, re.M)
    assert set(rows) == event_names()
    assert len(rows) == len(set(rows))


def test_the_import_line_names_every_event():
    line = re.search(
        r"from beanie\.actions import ([^`]+)`", section("Events")
    )
    assert line is not None
    assert set(line.group(1).split(", ")) == event_names()


def test_the_methods_table_says_what_restore_runs():
    table = section("Events")
    assert re.search(
        r"^\| `restore\(\)` on a document[^|]*\| `Restore`", table, re.M
    )
    assert re.search(
        r"^\| `restore\(\)` on a query[^|]*\| no hooks", table, re.M
    )


def test_the_methods_table_says_that_refresh_fires_no_event():
    table = section("Events")
    assert re.search(r"^\| `refresh\(\)`[^|]*\| no hooks", table, re.M)
