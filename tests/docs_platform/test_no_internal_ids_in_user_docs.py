"""The pages of the user (docs/odm, docs/frame, docs/batteries, docs/auth, the
index) do not name a row, a decision or a task of the team: a reader cannot look
them up and the sentence has to carry the rule itself. The changelog, the guide
and docs/project are the places that point to ids on purpose."""

import re
from pathlib import Path

from tests.support.process import REPOSITORY

REPO = REPOSITORY
FOLDERS = ("odm", "frame", "batteries", "auth")
INTERNAL = re.compile(
    r"\brows? \d+|\bdecisions? \d+|\bBEANI-\d+|\bof Roman\b|\bissue #\d+"
)


def _pages() -> list[Path]:
    pages = [REPO / "docs" / "index.md"]
    for folder in FOLDERS:
        pages += sorted((REPO / "docs" / folder).rglob("*.md"))
    return pages


def _found(text: str) -> list[str]:
    return [m.group(0) for m in INTERNAL.finditer(text)]


def test_no_page_of_the_user_names_a_row_a_decision_or_a_task():
    bad = {}
    for page in _pages():
        rel = page.relative_to(REPO).as_posix()
        text = page.read_text(encoding="utf8")
        found = _found(text)
        if found:
            bad[rel] = found
    assert not bad, bad


def test_the_pattern_finds_what_it_is_meant_to_find():
    for text in (
        "row 460 of Roman",
        "decision 763 A",
        "(BEANI-2087)",
        "issue #597",
        "decisions 36",
    ):
        assert _found(text), text
    assert not _found("a decision about rows, the fourth row of a table")
