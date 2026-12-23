"""`delete(hard=True)` of a class with soft delete removes the row for real,
alone and through links (rows D18, D28, LO2): the removal of one document,
the delete actions, a session, a bulk writer, the keyword arguments of the
driver, and the cascade down the loaded links."""

import pytest
from bson import ObjectId
from pydantic import Field
from pymongo import monitoring

from beanie import Document
from beanie.actions import Before, Delete, after_event, before_event
from beanie.bulk import BulkWriter
from beanie.exceptions import DocumentNotSavedError
from beanie.fields import BackLink, DeleteRules, Link
from tests.support.database import init

pytestmark = pytest.mark.feature

SEEN: list[str] = []


class Tag(Document):
    text: str = ""

    class Settings:
        use_soft_delete = True


class Pebble(Document):
    text: str = ""


class Backer(Document):
    text: str = ""
    owner: BackLink["Memo"] = Field(
        default=None, json_schema_extra={"original_field": "backers"}
    )

    class Settings:
        use_soft_delete = True


class Memo(Document):
    title: str = ""
    main_tag: Link[Tag] | None = None
    tags: list[Link[Tag]] = Field(default_factory=list)
    plain: Link[Pebble] | None = None
    backers: list[Link[Backer]] = Field(default_factory=list)

    class Settings:
        use_soft_delete = True

    @before_event(Delete)
    def before_delete(self):
        SEEN.append("before")

    @after_event(Delete)
    def after_delete(self):
        SEEN.append("after")


class Twin(Document):
    name: str = ""
    peer: Link["Twin"] | None = None

    class Settings:
        use_soft_delete = True


class DeleteLog(monitoring.CommandListener):
    """A real command listener of the driver: the delete commands that go to
    the database of the running test."""

    def __init__(self) -> None:
        self.database: str | None = None
        self.commands: list[dict] = []

    def started(self, event: monitoring.CommandStartedEvent) -> None:
        if (
            event.database_name == self.database
            and event.command_name == "delete"
        ):
            self.commands.append(
                {
                    "collection": event.command["delete"],
                    "lsid": event.command.get("lsid"),
                    "comment": event.command.get("comment"),
                }
            )

    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        pass

    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        pass


recorder = DeleteLog()
monitoring.register(recorder)


@pytest.fixture
async def recorded():
    async with init(Tag, Pebble, Backer, Memo, Twin) as database:
        SEEN.clear()
        recorder.database = database.name
        recorder.commands.clear()
        yield database
    SEEN.clear()


async def count(database, collection):
    return await database.database[collection].count_documents({})


async def make_memo(loaded=True):
    tag_a = await Tag(text="a").insert()
    tag_b = await Tag(text="b").insert()
    tag_c = await Tag(text="c").insert()
    plain = await Pebble(text="p").insert()
    backer = await Backer(text="back").insert()
    memo = await Memo(
        title="m",
        main_tag=tag_a,
        tags=[tag_b, tag_c],
        plain=plain,
        backers=[backer],
    ).insert()
    return await Memo.get(memo.id, fetch_links=loaded)


# The removal of one document


async def test_a_live_document_is_removed_for_real(recorded):
    memo = await Memo(title="m").insert()

    result = await memo.delete(hard=True)

    assert result.deleted_count == 1
    assert await count(recorded, "Memo") == 0
    assert await Memo.find_one(Memo.id == memo.id, with_deleted=True) is None
    assert SEEN == ["before", "after"]


async def test_skipped_delete_actions_do_not_run(recorded):
    memo = await Memo(title="m").insert()

    await memo.delete(hard=True, skip_actions=[Before])
    assert SEEN == ["after"]

    SEEN.clear()
    other = await Memo(title="n").insert()
    await other.delete(
        hard=True, skip_actions=["before_delete", "after_delete"]
    )
    assert SEEN == []


async def test_a_document_that_is_marked_deleted_is_removed_too(recorded):
    memo = await Memo(title="m").insert()
    await memo.delete()
    assert await count(recorded, "Memo") == 1

    await memo.delete(hard=True)

    assert await count(recorded, "Memo") == 0


async def test_a_document_that_is_not_stored_gives_zero_removed(recorded):
    result = await Memo(id=ObjectId(), title="never").delete(hard=True)

    assert result.deleted_count == 0


async def test_a_document_without_an_id_is_refused(recorded):
    # delete() of a document without an id raises before any hook
    with pytest.raises(DocumentNotSavedError):
        await Memo(title="never").delete(hard=True)


async def test_a_bulk_writer_queues_the_removal(recorded):
    memo = await Memo(title="m").insert()

    async with BulkWriter() as writer:
        result = await memo.delete(hard=True, bulk_writer=writer)
        assert result is None
        assert await count(recorded, "Memo") == 1

    assert await count(recorded, "Memo") == 0


async def test_the_removal_runs_in_the_given_session(recorded):
    memo = await Memo(title="m").insert()
    recorder.commands.clear()

    async with recorded.client.start_session() as session:
        await memo.delete(hard=True, session=session)
        expected = session.session_id

    assert [c["lsid"] for c in recorder.commands] == [expected]


async def test_other_keyword_arguments_go_to_the_driver(recorded):
    memo = await Memo(title="m").insert()
    recorder.commands.clear()

    await memo.delete(hard=True, comment="from-hard-delete")

    assert [c["comment"] for c in recorder.commands] == ["from-hard-delete"]


# Links


async def test_without_delete_links_no_linked_document_is_touched(recorded):
    memo = await make_memo()

    await memo.delete(hard=True)

    assert await count(recorded, "Memo") == 0
    assert await count(recorded, "Tag") == 3
    assert await count(recorded, "Pebble") == 1
    assert await count(recorded, "Backer") == 1


async def test_delete_links_removes_the_loaded_linked_documents_for_good(
    recorded,
):
    memo = await make_memo()

    await memo.delete(hard=True, link_rule=DeleteRules.DELETE_LINKS)

    for collection in ("Memo", "Tag", "Pebble", "Backer"):
        assert await count(recorded, collection) == 0


async def test_a_linked_document_marked_deleted_is_removed_too(recorded):
    memo = await make_memo()
    await memo.main_tag.delete()
    assert await count(recorded, "Tag") == 3

    await memo.delete(hard=True, link_rule=DeleteRules.DELETE_LINKS)

    assert await count(recorded, "Tag") == 0


async def test_links_that_were_not_loaded_are_not_touched(recorded):
    memo = await make_memo(loaded=False)

    await memo.delete(hard=True, link_rule=DeleteRules.DELETE_LINKS)

    assert await count(recorded, "Memo") == 0
    assert await count(recorded, "Tag") == 3
    assert await count(recorded, "Pebble") == 1


async def test_an_optional_link_that_is_none_is_skipped(recorded):
    memo = await Memo(title="m").insert()
    loaded = await Memo.get(memo.id, fetch_links=True)

    await loaded.delete(hard=True, link_rule=DeleteRules.DELETE_LINKS)

    assert await count(recorded, "Memo") == 0


async def test_documents_that_link_to_each_other_are_both_removed(recorded):
    first = await Twin(name="a").insert()
    second = await Twin(name="b", peer=first).insert()
    first.peer = second
    second.peer = first

    await first.delete(hard=True, link_rule=DeleteRules.DELETE_LINKS)

    assert await count(recorded, "Twin") == 0
