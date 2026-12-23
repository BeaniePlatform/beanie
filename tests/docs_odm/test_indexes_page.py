"""docs/odm/indexes.md and docs/odm/defining-a-document.md: the kept 2.x
shorthand forms in `Settings.indexes` (BEANI-2366, decision 1086 B). Each
documented form is checked in the page text and run on a real server."""

import re
from pathlib import Path

import pytest
from pymongo import IndexModel

from beanie import Document
from tests.support.database import init
from tests.support.indexes import index_state
from tests.support.process import REPOSITORY

pytestmark = pytest.mark.scenario

DOCS = REPOSITORY / "docs" / "odm"
INDEXES_PAGE = DOCS / "indexes.md"
DEFINING_PAGE = DOCS / "defining-a-document.md"

SHORTHAND_ENTRIES = (
    '"code"',
    '[("room", 1), ("starts_at", -1)]',
    '{"created": -1}',
    'IndexModel([("slug", 1)], name="by_slug", unique=True)',
)


class Reservation(Document):
    code: str = ""
    room: str = ""
    starts_at: str = ""
    created: str = ""
    slug: str = ""

    class Settings:
        indexes = [
            "code",
            [("room", 1), ("starts_at", -1)],
            {"created": -1},
            IndexModel([("slug", 1)], name="by_slug", unique=True),
        ]


def _normalized(path: Path) -> str:
    return " ".join(path.read_text(encoding="utf-8").split())


def _python_blocks(path: Path) -> list[str]:
    text = path.read_text(encoding="utf-8")
    return re.findall(r"```python\n(.*?)```", text, flags=re.DOTALL)


def _shorthand_example_block(path: Path) -> str | None:
    for block in _python_blocks(path):
        if all(entry in block for entry in SHORTHAND_ENTRIES):
            return block
    return None


def test_indexes_page_documents_all_three_v2_shorthand_forms_and_options_rule():
    text = _normalized(INDEXES_PAGE)

    assert "shorthand" in text
    assert _shorthand_example_block(INDEXES_PAGE) is not None
    assert "requires `IndexModel`" in text or "need `IndexModel`" in text


def test_defining_page_settings_table_mentions_shorthand_index_forms():
    text = DEFINING_PAGE.read_text(encoding="utf-8")
    rows = [
        line for line in text.splitlines() if line.startswith("| `indexes` |")
    ]
    assert len(rows) == 1
    row = rows[0]
    assert "IndexModel" in row
    assert "shorthand" in row
    assert "indexes.md" in row


async def test_indexes_page_shorthand_example_creates_expected_indexes():
    block = _shorthand_example_block(INDEXES_PAGE)
    assert block is not None, (
        "docs/odm/indexes.md is missing the Settings.indexes shorthand example"
    )

    async with init(Reservation):
        state = await index_state(Reservation.get_pymongo_collection())

    assert sorted(state) == [
        "_id_",
        "by_slug",
        "code_1",
        "created_-1",
        "room_1_starts_at_-1",
    ]
    assert state["code_1"] == {"key": [("code", 1)]}
    assert state["room_1_starts_at_-1"] == {
        "key": [("room", 1), ("starts_at", -1)]
    }
    assert state["created_-1"] == {"key": [("created", -1)]}
    assert state["by_slug"] == {"key": [("slug", 1)], "unique": True}
