"""`delete(link_rule=DeleteRules.DELETE_LINKS)` of a document of a class with
soft delete (rows LO1, D29, D30, D19): the linked documents follow their
kind (a soft one is marked, a plain one is removed), the cascade walks lists,
back links and nested links, ends in a cycle, and skips what is not loaded.
The owner wraps the linked documents: the hook tests assert the exact order."""

import pytest
from pydantic import Field
from pymongo import monitoring

from beanie import Document
from beanie.actions import (
    Before,
    Delete,
    Save,
    after_event,
    before_event,
)
from beanie.fields import BackLink, DeleteRules, Link
from tests.support.database import init

pytestmark = pytest.mark.feature

RULE = DeleteRules.DELETE_LINKS
CALLS: list[str] = []


class Tag(Document):
    label: str = ""

    class Settings:
        use_soft_delete = True

    @before_event(Delete)
    def note_before(self):
        CALLS.append(f"before tag {self.label}")

    @after_event(Delete)
    def note_after(self):
        CALLS.append(f"after tag {self.label}")


class Comment(Document):
    body: str = ""

    @before_event(Delete)
    def note_before(self):
        CALLS.append(f"before comment {self.body}")


class Note(Document):
    text: str = ""
    tag: Link[Tag] | None = None
    tags: list[Link[Tag]] = Field(default_factory=list)
    comment: Link[Comment] | None = None

    class Settings:
        use_soft_delete = True

    @before_event(Delete)
    def note_before(self):
        CALLS.append(f"before note {self.text}")

    @before_event(Save)
    def note_saving(self):
        CALLS.append(f"save note {self.text}")

    @after_event(Delete)
    def note_after(self):
        CALLS.append(f"after note {self.text}")


class Owner(Document):
    name: str = ""
    notes: list[BackLink["OwnedNote"]] = Field(
        default_factory=list, json_schema_extra={"original_field": "owner"}
    )

    class Settings:
        use_soft_delete = True


class Notebook(Document):
    name: str = ""
    note: Link[Note] | None = None

    class Settings:
        use_soft_delete = True


class Ping(Document):
    name: str = ""
    other: Link["Pong"] | None = None

    class Settings:
        use_soft_delete = True

    @before_event(Delete)
    def note_before(self):
        CALLS.append(f"before ping {self.name}")


class Pong(Document):
    name: str = ""
    other: Link[Ping] | None = None

    class Settings:
        use_soft_delete = True

    @before_event(Delete)
    def note_before(self):
        CALLS.append(f"before pong {self.name}")


class OwnedNote(Document):
    text: str = ""
    owner: Link[Owner] | None = None

    class Settings:
        use_soft_delete = True


class MarkLog(monitoring.CommandListener):
    """A real command listener of the driver: the sessions of the writes that
    mark a row (`findAndModify`) in the database of the running test."""

    def __init__(self) -> None:
        self.database: str | None = None
        self.sessions: list[tuple[str, dict]] = []

    def started(self, event: monitoring.CommandStartedEvent) -> None:
        if (
            event.database_name == self.database
            and event.command_name == "findAndModify"
        ):
            self.sessions.append(
                (event.command["findAndModify"], event.command.get("lsid"))
            )

    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        pass

    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        pass


log = MarkLog()
monitoring.register(log)


@pytest.fixture
async def database():
    async with init(
        Tag, Comment, Note, Owner, Notebook, Ping, Pong, OwnedNote
    ) as database:
        CALLS.clear()
        log.database = database.name
        log.sessions.clear()
        yield database
    CALLS.clear()


async def row(model, document):
    return await model.get_pymongo_collection().find_one({"_id": document.id})


async def loaded(model, document, **kwargs):
    found = await model.find(
        model.id == document.id, with_deleted=True, fetch_links=True, **kwargs
    ).to_list()
    return found[0]


async def make_note():
    tag = await Tag(label="t").insert()
    comment = await Comment(body="c").insert()
    note = await Note(text="n", tag=tag, comment=comment, tags=[tag]).insert()
    return note, tag, comment


class TestCascade:
    async def test_linked_documents_follow_their_kind(self, database):
        note, tag, comment = await make_note()
        found = await loaded(Note, note)
        assert (await found.delete(link_rule=RULE)).deleted_count == 1
        assert (await row(Note, note))["_deleted_at"] is not None
        assert (await row(Tag, tag))["_deleted_at"] is not None
        assert await row(Comment, comment) is None
        assert await Tag.find_one(Tag.id == tag.id) is None
        assert await Tag.find_one(Tag.id == tag.id, with_deleted=True)

    async def test_without_the_rule_nothing_is_touched(self, database):
        note, tag, comment = await make_note()
        found = await loaded(Note, note)
        await found.delete()
        assert (await row(Note, note))["_deleted_at"] is not None
        assert (await row(Tag, tag))["_deleted_at"] is None
        assert await row(Comment, comment) is not None

    async def test_a_list_of_links_and_a_none_link(self, database):
        tags = [await Tag(label=f"l{i}").insert() for i in range(3)]
        note = await Note(text="n", tags=tags).insert()
        found = await loaded(Note, note)
        assert found.tag is None
        await found.delete(link_rule=RULE)
        for tag in tags:
            assert (await row(Tag, tag))["_deleted_at"] is not None

    async def test_back_links(self, database):
        owner = await Owner(name="o").insert()
        notes = [
            await OwnedNote(text=f"n{i}", owner=owner).insert()
            for i in range(2)
        ]
        found = await loaded(Owner, owner)
        assert len(found.notes) == 2
        await found.delete(link_rule=RULE)
        assert (await row(Owner, owner))["_deleted_at"] is not None
        for item in notes:
            assert (await row(OwnedNote, item))["_deleted_at"] is not None

    async def test_links_that_were_not_loaded_are_not_touched(self, database):
        note, tag, comment = await make_note()
        plain = await Note.find_one(Note.id == note.id)
        await plain.delete(link_rule=RULE)
        assert (await row(Note, note))["_deleted_at"] is not None
        assert (await row(Tag, tag))["_deleted_at"] is None
        assert await row(Comment, comment) is not None

    async def test_the_same_linked_document_twice_in_a_list(self, database):
        tag = await Tag(label="twice").insert()
        note = await Note(text="n", tags=[tag, tag]).insert()
        found = await loaded(Note, note)
        await found.delete(link_rule=RULE)
        assert (await row(Tag, tag))["_deleted_at"] is not None

    async def test_a_linked_document_already_marked_stays_as_it_is(
        self, database
    ):
        note, tag, _ = await make_note()
        await tag.delete()
        stamp = (await row(Tag, tag))["_deleted_at"]
        CALLS.clear()
        found = await loaded(Note, note)
        await found.delete(link_rule=RULE)
        assert (await row(Tag, tag))["_deleted_at"] == stamp
        assert not [c for c in CALLS if "tag" in c]

    async def test_two_levels_when_two_are_loaded(self, database):
        note, tag, comment = await make_note()
        deep = await Notebook(name="d", note=note).insert()
        found = await loaded(Notebook, deep, nesting_depth=2)
        await found.delete(link_rule=RULE)
        assert (await row(Notebook, deep))["_deleted_at"] is not None
        assert (await row(Note, note))["_deleted_at"] is not None
        assert (await row(Tag, tag))["_deleted_at"] is not None
        assert await row(Comment, comment) is None

    async def test_one_level_leaves_the_second_alone(self, database):
        note, tag, comment = await make_note()
        deep = await Notebook(name="d", note=note).insert()
        found = await loaded(Notebook, deep, nesting_depth=1)
        await found.delete(link_rule=RULE)
        assert (await row(Note, note))["_deleted_at"] is not None
        assert (await row(Tag, tag))["_deleted_at"] is None
        assert await row(Comment, comment) is not None

    async def test_a_cycle_ends_and_each_document_is_handled_once(
        self, database
    ):
        first = await Ping(name="a").insert()
        second = await Pong(name="b", other=first).insert()
        first.other = second
        await first.save()
        found = await loaded(Ping, first, nesting_depth=3)
        await found.delete(link_rule=RULE)
        assert (await row(Ping, first))["_deleted_at"] is not None
        assert (await row(Pong, second))["_deleted_at"] is not None
        assert CALLS.count("before ping a") == 1
        assert CALLS.count("before pong b") == 1


class TestActions:
    async def test_every_document_runs_its_own_delete_actions(self, database):
        note, _, _ = await make_note()
        found = await loaded(Note, note)
        CALLS.clear()
        await found.delete(link_rule=RULE)
        assert CALLS == [
            "before note n",
            "before tag t",
            "before comment c",
            "after tag t",
            "after note n",
        ]

    async def test_skip_actions_applies_to_the_owner_only(self, database):
        note, _, _ = await make_note()
        found = await loaded(Note, note)
        CALLS.clear()
        await found.delete(link_rule=RULE, skip_actions=[Before])
        assert CALLS == [
            "before tag t",
            "before comment c",
            "after tag t",
            "after note n",
        ]


class TestOwnerAlreadyMarked:
    async def test_the_owner_is_not_written_and_runs_no_action(self, database):
        note, tag, comment = await make_note()
        await (await Note.get(note.id)).delete()
        stamp = (await row(Note, note))["_deleted_at"]
        found = await loaded(Note, note)
        CALLS.clear()
        await found.delete(link_rule=RULE)
        assert (await row(Note, note))["_deleted_at"] == stamp
        assert not [c for c in CALLS if "note n" in c]
        assert (await row(Tag, tag))["_deleted_at"] is not None
        assert await row(Comment, comment) is None

    async def test_links_added_later_are_finished_by_a_repeat(self, database):
        note = await Note(text="n").insert()
        await note.delete()
        later = await Tag(label="later").insert()
        stored = await loaded(Note, note)
        stored.tag = later
        await stored.save(with_deleted=True)
        again = await loaded(Note, note)
        await again.delete(link_rule=RULE)
        assert (await row(Tag, later))["_deleted_at"] is not None

    async def test_without_the_rule_nothing_is_written(self, database):
        note, tag, _ = await make_note()
        found = await loaded(Note, note)
        await found.delete()
        stamp = (await row(Note, note))["_deleted_at"]
        again = await loaded(Note, note)
        CALLS.clear()
        await again.delete()
        assert (await row(Note, note))["_deleted_at"] == stamp
        assert CALLS == []
        assert (await row(Tag, tag))["_deleted_at"] is None

    async def test_three_calls_in_a_row(self, database):
        note, tag, comment = await make_note()
        for _ in range(3):
            found = await loaded(Note, note)
            await found.delete(link_rule=RULE)
        assert (await row(Note, note))["_deleted_at"] is not None
        assert (await row(Tag, tag))["_deleted_at"] is not None
        assert await row(Comment, comment) is None


class TestSessionAndWriter:
    async def test_every_write_of_the_cascade_uses_the_session(self, database):
        note, _, _ = await make_note()
        found = await loaded(Note, note)
        log.sessions.clear()
        async with database.client.start_session() as session:
            await found.delete(link_rule=RULE, session=session)
            expected = session.session_id
        assert {name for name, _ in log.sessions} == {"Note", "Tag"}
        assert all(lsid == expected for _, lsid in log.sessions)
