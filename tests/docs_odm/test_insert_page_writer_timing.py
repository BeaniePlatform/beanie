"""docs/odm/insert.md, "With a bulk writer": when the `after_event` actions of
a queued write run. The page said "when the operation is queued, not at
`commit()`", and the code (and actions.md) does it at `commit()`, for an
operation that the database applied."""

from beanie import Document
from beanie.actions import Save, after_event
from beanie.bulk import BulkWriter
from tests.support.process import REPOSITORY

PAGE = REPOSITORY / "docs" / "odm" / "insert.md"
TRACE: list[str] = []


class WtItem(Document):
    name: str

    class Settings:
        name = "doc_wt_item"

    @after_event(Save)
    def _after(self):
        TRACE.append(f"after {self.name}")


async def test_the_after_action_of_a_queued_save_runs_at_commit(fresh):
    TRACE.clear()
    await fresh(WtItem)
    writer = BulkWriter()
    await WtItem(name="a").save(bulk_writer=writer)
    assert TRACE == []
    await writer.commit()
    assert TRACE == ["after a"]


def test_the_page_says_the_after_actions_run_at_commit():
    text = PAGE.read_text(encoding="utf8")
    assert "done when the operation is queued" not in text
    assert "actions and the saved state are done at `commit()`" in text
