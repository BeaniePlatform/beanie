"""docs/odm/defining-a-document.md, docs/odm/insert.md, and docs/odm/update.md:
the single rule for in-memory document values after writes (BEANI-2365,
decision 1084 C). Checks the documented rule and runs the timezone example on
a real MongoDB server."""

import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from beanie import Document
from tests.support.database import init
from tests.support.process import REPOSITORY

pytestmark = pytest.mark.scenario

DOCS = REPOSITORY / "docs" / "odm"
DEFINING_PAGE = DOCS / "defining-a-document.md"
INSERT_PAGE = DOCS / "insert.md"
UPDATE_PAGE = DOCS / "update.md"

PLUS_TWO = timezone(timedelta(hours=2))

RELOADING_METHODS = (
    "`save_changes()`",
    "`update()`",
    "`set()`",
    "`inc()`",
    "`current_date()`",
)
NON_RELOADING_METHODS = (
    "`insert()`",
    "`save()`",
    "`replace()`",
)

EXAMPLE_SEQUENCE = (
    "moment = await Moment(when=datetime(2026, 1, 2, 12, 0, tzinfo=plus_two)).insert()",
    "moment.when  # datetime(2026, 1, 2, 12, 0, tzinfo=plus_two)",
    "await moment.save()",
    "moment.when  # datetime(2026, 1, 2, 12, 0, tzinfo=plus_two)",
    "await moment.replace()",
    "moment.when  # datetime(2026, 1, 2, 12, 0, tzinfo=plus_two)",
    "moment.when = datetime(2026, 1, 3, 12, 0, tzinfo=plus_two)",
    "await moment.save_changes()",
    "moment.when  # datetime(2026, 1, 3, 10, 0) (naive UTC)",
)


class ScheduledMoment(Document):
    when: datetime

    class Settings:
        use_state_management = True


def _section(path: Path, heading: str) -> str:
    text = path.read_text(encoding="utf-8")
    marker = f"\n{heading}\n"
    assert marker in text, f"{path.name} is missing heading {heading!r}"
    level = len(heading.split(" ", 1)[0])
    body = text.split(marker, 1)[1]
    heading_re = re.compile(rf"^#{{1,{level}}} ")
    in_fence = False
    collected: list[str] = []
    for line in body.splitlines():
        if line.startswith("```"):
            in_fence = not in_fence
        elif not in_fence and heading_re.match(line):
            break
        collected.append(line)
    return "\n".join(collected)


def _normalized(text: str) -> str:
    return " ".join(text.split())


def _prose_clauses(section: str) -> list[str]:
    prose = re.sub(r"```.*?```", "", section, flags=re.DOTALL)
    return [
        clause.strip()
        for clause in re.split(r"(?:\.\s+|;\s+)", _normalized(prose))
        if clause.strip()
    ]


def _python_blocks(text: str) -> list[str]:
    return re.findall(r"```python\n(.*?)```", text, flags=re.DOTALL)


def _in_memory_example_block(text: str) -> str | None:
    for block in _python_blocks(text):
        normalized = re.sub(r"\(\s+", "(", block)
        normalized = re.sub(r"\s+\)", ")", normalized)
        lines = [line.strip() for line in normalized.splitlines()]
        cursor = 0
        for expected in EXAMPLE_SEQUENCE:
            try:
                index = lines.index(expected, cursor)
            except ValueError:
                break
            cursor = index + 1
        else:
            return block
    return None


def test_defining_page_documents_the_single_rule_for_in_memory_values():
    section = _section(DEFINING_PAGE, "### In-memory values after a write")
    clauses = _prose_clauses(section)

    reloading_clauses = [
        clause
        for clause in clauses
        if all(method in clause for method in RELOADING_METHODS)
        and ("reloads" in clause or "reload" in clause)
        and "what MongoDB returned" in clause
        and not any(method in clause for method in NON_RELOADING_METHODS)
    ]
    assert reloading_clauses, (
        "missing clause binding save_changes()/update()/set()/inc()/current_date() "
        "to reloading what MongoDB returned"
    )

    non_reloading_clauses = [
        clause
        for clause in clauses
        if all(method in clause for method in NON_RELOADING_METHODS)
        and "`BulkWriter`" in clause
        and ("does not reload" in clause or "do not reload" in clause)
        and ("not changed" in clause or "unchanged" in clause)
        and not any(method in clause for method in RELOADING_METHODS)
    ]
    assert non_reloading_clauses, (
        "missing clause binding insert()/save()/replace()/BulkWriter "
        "to not reloading and leaving the in-memory object unchanged"
    )
    assert _in_memory_example_block(section) is not None


def test_defining_page_timezone_section_links_to_the_in_memory_rule():
    section = _section(DEFINING_PAGE, "### Dates and times with a time zone")
    clauses = _prose_clauses(section)

    assert "in-memory-values-after-a-write" in _normalized(section)
    kept_clauses = [
        clause
        for clause in clauses
        if all(method in clause for method in NON_RELOADING_METHODS)
        and ("keeps" in clause or "unchanged" in clause)
        and not any(method in clause for method in RELOADING_METHODS)
    ]
    assert kept_clauses, (
        "timezone section must bind insert()/save()/replace() to keeping the zone"
    )
    reloaded_clauses = [
        clause
        for clause in clauses
        if "`save_changes()`" in clause
        and "`update()`" in clause
        and "what MongoDB returned" in clause
        and not any(method in clause for method in NON_RELOADING_METHODS)
    ]
    assert reloaded_clauses, (
        "timezone section must bind save_changes()/update() to what MongoDB returned"
    )


def test_insert_page_states_that_insert_does_not_reload():
    section = _section(INSERT_PAGE, "## Insert one document")
    clauses = _prose_clauses(section)

    matching = [
        clause
        for clause in clauses
        if "`insert()`" in clause
        and "does not reload" in clause
        and ("not changed" in clause or "unchanged" in clause)
    ]
    assert matching, (
        "insert.md must state in one clause that insert() does not reload "
        "and leaves in-memory values unchanged"
    )
    assert (
        "defining-a-document.md#in-memory-values-after-a-write"
        in _normalized(section)
    )


def test_update_page_states_reload_rule_for_save_replace_and_save_changes():
    section = _section(UPDATE_PAGE, "## Replace a document")
    clauses = _prose_clauses(section)

    non_reloading = [
        clause
        for clause in clauses
        if "`save()`" in clause
        and "`replace()`" in clause
        and "do not reload" in clause
        and ("not changed" in clause or "unchanged" in clause)
        and "`save_changes()`" not in clause
    ]
    assert non_reloading, (
        "update.md must bind save() and replace() to not reloading"
    )

    reloading = [
        clause
        for clause in clauses
        if "`save_changes()`" in clause
        and "reloads" in clause
        and "what MongoDB returned" in clause
        and "`save()`" not in clause
        and "`replace()`" not in clause
    ]
    assert reloading, (
        "update.md must bind save_changes() to reloading what MongoDB returned"
    )
    assert (
        "defining-a-document.md#in-memory-values-after-a-write"
        in _normalized(section)
    )


async def test_defining_page_in_memory_example_matches_real_mongodb():
    section = _section(DEFINING_PAGE, "### In-memory values after a write")
    block = _in_memory_example_block(section)
    assert block is not None, (
        "defining-a-document.md is missing the ordered in-memory write example "
        "with mutation before save_changes() and documented outcomes"
    )

    async with init(ScheduledMoment):
        first = datetime(2026, 1, 2, 12, 0, tzinfo=PLUS_TWO)
        moment = await ScheduledMoment(when=first).insert()
        assert moment.when == first
        assert moment.when.utcoffset() == timedelta(hours=2)

        await moment.save()
        assert moment.when == first
        assert moment.when.utcoffset() == timedelta(hours=2)

        await moment.replace()
        assert moment.when == first
        assert moment.when.utcoffset() == timedelta(hours=2)

        moment.when = datetime(2026, 1, 3, 12, 0, tzinfo=PLUS_TWO)
        await moment.save_changes()
        assert moment.when == datetime(2026, 1, 3, 10, 0)
        assert moment.when.tzinfo is None
