"""The branches around the skip parameters of `replace`, `save`, `delete` and
the hard delete: errors that come before any write, the revision check of
`replace`, and a `save` that clears `None` fields when the actions are
skipped."""

import pytest

from beanie import Document
from beanie.actions import (
    Delete,
    Insert,
    Replace,
    Save,
    SkipActionsOn,
    Update,
    after_event,
    before_event,
)
from beanie.bulk import BulkWriter
from beanie.exceptions import (
    DocumentNotFoundError,
    MissingIdError,
    RevisionConflictError,
)
from beanie.fields import DeleteRules, Link, WriteRules
from tests.support.database import init

pytestmark = pytest.mark.contract

OWNER = SkipActionsOn.OWNER
EVERYTHING = SkipActionsOn.OWNER_AND_LINKS

CALLS: list[str] = []


class Recorded:
    """Before and after hooks of the five events. A hook writes
    `<b or a>-<event>:<name of the document>` into CALLS."""

    @before_event(Insert)
    def b_insert(self):
        CALLS.append(f"b-insert:{self.name}")

    @after_event(Insert)
    def a_insert(self):
        CALLS.append(f"a-insert:{self.name}")

    @before_event(Replace)
    def b_replace(self):
        CALLS.append(f"b-replace:{self.name}")

    @after_event(Replace)
    def a_replace(self):
        CALLS.append(f"a-replace:{self.name}")

    @before_event(Save)
    def b_save(self):
        CALLS.append(f"b-save:{self.name}")

    @after_event(Save)
    def a_save(self):
        CALLS.append(f"a-save:{self.name}")

    @before_event(Update)
    def b_update(self):
        CALLS.append(f"b-update:{self.name}")

    @after_event(Update)
    def a_update(self):
        CALLS.append(f"a-update:{self.name}")

    @before_event(Delete)
    def b_delete(self):
        CALLS.append(f"b-delete:{self.name}")

    @after_event(Delete)
    def a_delete(self):
        CALLS.append(f"a-delete:{self.name}")


class Part(Recorded, Document):
    name: str = ""


class Whole(Recorded, Document):
    name: str = ""
    part: Link[Part] | None = None


class Revised(Document):
    name: str = ""

    class Settings:
        use_revision = True


class Sparse(Document):
    name: str = ""
    extra: str | None = "x"

    class Settings:
        keep_nulls = False


@pytest.fixture(autouse=True)
def _clean_calls():
    CALLS.clear()
    yield
    CALLS.clear()


@pytest.fixture
async def database():
    async with init(Part, Whole) as database:
        yield database


@pytest.fixture
async def revised_database():
    async with init(Revised) as database:
        yield database


@pytest.fixture
async def sparse_database():
    async with init(Sparse) as database:
        yield database


async def count(model) -> int:
    return await model.get_pymongo_collection().count_documents({})


async def test_replace_without_an_id_is_refused_before_any_hook(database):
    with pytest.raises(MissingIdError):
        await Whole(name="w").replace(skip_actions_on=EVERYTHING)
    assert CALLS == []
    assert await count(Whole) == 0


async def test_replace_with_a_changed_revision_is_refused(revised_database):
    row = Revised(name="a")
    await row.insert()
    stale = await Revised.get(row.id)
    row.name = "b"
    await row.replace()
    stale.name = "c"
    with pytest.raises(RevisionConflictError):
        await stale.replace(skip_actions_on=OWNER)
    stored = await Revised.get_pymongo_collection().find_one({"_id": row.id})
    assert stored["name"] == "b"
    await stale.replace(ignore_revision=True, skip_actions_on=OWNER)
    stored = await Revised.get_pymongo_collection().find_one({"_id": row.id})
    assert stored["name"] == "c"


async def test_replace_of_a_row_that_is_gone_raises_not_found(database):
    row = Whole(name="w")
    await row.insert()
    await Whole.get_pymongo_collection().delete_many({})
    with pytest.raises(DocumentNotFoundError):
        await row.replace(skip_actions_on=OWNER)


async def test_save_clears_none_fields_when_the_actions_are_skipped(
    sparse_database,
):
    row = Sparse(name="n", extra="e")
    await row.insert()
    row.extra = None
    await row.save(skip_actions_on=EVERYTHING)
    stored = await Sparse.get_pymongo_collection().find_one({"_id": row.id})
    assert "extra" not in stored
    assert stored["name"] == "n"


async def test_save_without_none_fields_writes_the_values(sparse_database):
    row = Sparse(name="n", extra="e")
    await row.insert()
    row.name = "m"
    await row.save(skip_actions_on=OWNER)
    stored = await Sparse.get_pymongo_collection().find_one({"_id": row.id})
    assert stored["name"] == "m"
    assert stored["extra"] == "e"


async def test_a_hard_cascade_is_queued_and_applied_at_commit(database):
    whole = Whole(name="w", part=Part(name="p"))
    await whole.insert(link_rule=WriteRules.WRITE)
    whole = await Whole.get(whole.id, fetch_links=True)
    CALLS.clear()
    writer = BulkWriter()
    await whole.delete(
        link_rule=DeleteRules.DELETE_LINKS,
        bulk_writer=writer,
        skip_actions_on=EVERYTHING,
        hard=True,
    )
    assert CALLS == []
    assert len(writer.operations) == 2
    # nothing is changed before commit
    assert await count(Part) == 1
    await writer.commit()
    assert await count(Part) == 0
    assert await count(Whole) == 0


async def test_a_queued_delete_takes_the_skip_parameters(database):
    whole = Whole(name="w", part=Part(name="p"))
    await whole.insert(link_rule=WriteRules.WRITE)
    whole = await Whole.get(whole.id, fetch_links=True)
    CALLS.clear()
    async with BulkWriter() as writer:
        await whole.delete(bulk_writer=writer, skip_actions_on=EVERYTHING)
    assert CALLS == []
    assert await count(Whole) == 0
    assert await count(Part) == 1
