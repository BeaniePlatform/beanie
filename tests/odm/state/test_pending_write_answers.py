"""Three honest questions about a document that has a saved state:
`is_changed`, `beanie_state.changes()` and the property `has_pending_write`,
checked with a table of examples and against the real write."""

import itertools
from typing import Any

import pytest
from pymongo import monitoring

from beanie import Document
from tests.support.database import init

pytestmark = pytest.mark.feature


class NoteKeepingNulls(Document):
    data: dict[str, Any] = {}
    rating: int | None = 1

    model_config = {"extra": "allow"}

    class Settings:
        use_state_management = True
        state_management_save_previous = True


class NoteDroppingNulls(Document):
    data: dict[str, Any] = {}
    rating: int | None = 1

    class Settings:
        use_state_management = True
        state_management_save_previous = True
        keep_nulls = False


class WriteCounter(monitoring.CommandListener):
    """A real command listener of the driver: the write commands that go to
    the database of the running test, one entry for each."""

    def __init__(self) -> None:
        self.database: str | None = None
        self.names: list[str] = []

    def started(self, event: monitoring.CommandStartedEvent) -> None:
        if event.database_name == self.database and event.command_name in (
            "update",
            "findAndModify",
        ):
            self.names.append(event.command_name)

    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        pass

    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        pass


writes = WriteCounter()
monitoring.register(writes)


@pytest.fixture
async def database():
    async with init(NoteKeepingNulls, NoteDroppingNulls) as database:
        yield database


@pytest.fixture
def sent(database):
    """The updates that go to the database of this test, one entry each."""
    writes.database = database.name
    writes.names.clear()
    return writes.names


def _answers(document):
    state = document.beanie_state
    return (
        state.is_changed,
        state.changes(),
        document.beanie_state.has_pending_write,
    )


# a class with keep_nulls False


@pytest.mark.parametrize(
    "old, new, is_changed, changes, pending",
    [
        ({"k": None}, {}, True, {"data.k": None}, True),
        ({}, {"k": None}, True, {"data.k": None}, False),
        ({"k": 1}, {"k": 1}, False, {}, False),
        ({"k": 1}, {"k": 2}, True, {"data.k": 2}, True),
    ],
)
async def test_the_rows_of_a_class_that_drops_nulls(
    database, old, new, is_changed, changes, pending
):
    document = await NoteDroppingNulls(data=old).insert()
    document.data = new
    assert _answers(document) == (is_changed, changes, pending)


async def test_a_field_set_to_none_is_named_with_none_when_nulls_are_dropped(
    database,
):
    document = await NoteDroppingNulls(rating=1).insert()
    document.rating = None
    assert _answers(document) == (True, {"rating": None}, True)
    await document.save_changes()
    row = await NoteDroppingNulls.get_pymongo_collection().find_one(
        {"_id": document.id}
    )
    assert "rating" not in row


# a class with keep_nulls True


@pytest.mark.parametrize(
    "old, new, is_changed, changes, pending",
    [
        ({}, {"k": None}, True, {"data.k": None}, False),
        ({"k": None}, {}, True, {"data.k": None}, True),
        ({"k": 1}, {"k": 2}, True, {"data.k": 2}, True),
        ({"k": 1}, {"k": 1}, False, {}, False),
    ],
)
async def test_the_rows_of_a_class_that_keeps_nulls(
    database, old, new, is_changed, changes, pending
):
    document = await NoteKeepingNulls(data=old).insert()
    document.data = new
    assert _answers(document) == (is_changed, changes, pending)


async def test_an_extra_field_that_becomes_null_is_named_but_not_written(
    database,
):
    document = await NoteKeepingNulls(flag=1).insert()
    document.other = None
    assert _answers(document) == (True, {"other": None}, False)


async def test_a_previous_changes_report_names_the_nulls_too(database):
    document = await NoteDroppingNulls(data={}).insert()
    document.data = {"k": None}
    await document.save_changes()
    document.data = {"k": None, "j": 1}
    await document.save_changes()
    assert document.beanie_state.previous_changes() == {
        "data.k": None,
        "data.j": 1,
    }


# the properties: against the strict comparison and against the real write

DOMAIN: list[dict[str, Any]] = [
    {},
    {"k": None},
    {"k": 1},
    {"k": 1, "j": None},
    {"j": None, "k": 1},
    {"k": {"x": None}},
    {"k": {}},
]


@pytest.mark.parametrize(
    "document_class", [NoteKeepingNulls, NoteDroppingNulls]
)
@pytest.mark.parametrize(
    "old, new", list(itertools.product(range(len(DOMAIN)), repeat=2))
)
async def test_the_answers_agree_with_each_other_and_with_the_write(
    database, document_class, old, new, sent
):
    document = await document_class(data=DOMAIN[old]).insert()
    collection = document_class.get_pymongo_collection()
    before = await collection.find_one({"_id": document.id})
    document.data = DOMAIN[new]

    is_changed = document.beanie_state.is_changed
    changes = document.beanie_state.changes()
    pending = document.beanie_state.has_pending_write

    # changes() is empty exactly when is_changed is False
    assert (changes == {}) == (not is_changed)
    # a write that is pending needs a difference
    assert not pending or is_changed
    await document.save_changes()
    after = await collection.find_one({"_id": document.id})
    # pending exactly when an update goes out; with no update the row stays
    assert pending == (len(sent) > 0)
    if not pending:
        assert before == after
    # the state follows the call: nothing is changed afterwards
    assert document.beanie_state.is_changed is False
    assert document.beanie_state.changes() == {}


async def test_has_pending_write_is_a_property_and_needs_no_call(database):
    document = await NoteKeepingNulls(data={"k": 1}).insert()
    assert document.beanie_state.has_pending_write is False
    document.data = {"k": 2}
    assert document.beanie_state.has_pending_write is True
    assert not callable(document.beanie_state.has_pending_write)


# the same properties for a field set to None and for extra fields

RATINGS = [1, None, 2]


@pytest.mark.parametrize(
    "document_class", [NoteKeepingNulls, NoteDroppingNulls]
)
@pytest.mark.parametrize(
    "old, new", list(itertools.product(range(len(RATINGS)), repeat=2))
)
async def test_the_answers_agree_for_a_field_that_is_set_to_none(
    database, document_class, old, new, sent
):
    document = await document_class(rating=RATINGS[old]).insert()
    collection = document_class.get_pymongo_collection()
    before = await collection.find_one({"_id": document.id})
    document.rating = RATINGS[new]
    is_changed = document.beanie_state.is_changed
    changes = document.beanie_state.changes()
    pending = document.beanie_state.has_pending_write
    assert (changes == {}) == (not is_changed)
    await document.save_changes()
    after = await collection.find_one({"_id": document.id})
    # pending exactly when an update goes out; with no update the row stays
    assert pending == (len(sent) > 0)
    if not pending:
        assert before == after


EXTRAS = [{}, {"flag": None}, {"flag": 1}, {"flag": None, "tag": 2}]


@pytest.mark.parametrize(
    "old, new", list(itertools.product(range(len(EXTRAS)), repeat=2))
)
async def test_the_answers_agree_for_extra_fields(database, old, new, sent):
    document = await NoteKeepingNulls(**EXTRAS[old]).insert()
    collection = NoteKeepingNulls.get_pymongo_collection()
    before = await collection.find_one({"_id": document.id})
    for name in list(document.__pydantic_extra__ or {}):
        delattr(document, name)
    for name, value in EXTRAS[new].items():
        setattr(document, name, value)
    is_changed = document.beanie_state.is_changed
    changes = document.beanie_state.changes()
    pending = document.beanie_state.has_pending_write
    assert (changes == {}) == (not is_changed)
    await document.save_changes()
    after = await collection.find_one({"_id": document.id})
    # pending exactly when an update goes out; with no update the row stays
    assert pending == (len(sent) > 0)
    if not pending:
        assert before == after


@pytest.mark.parametrize("held", [None, 5])
async def test_a_deleted_extra_field_is_removed_from_the_row(
    database, sent, held
):
    document = await NoteKeepingNulls(rating=1, flag=held).insert()
    collection = NoteKeepingNulls.get_pymongo_collection()
    assert "flag" in await collection.find_one({"_id": document.id})
    del document.flag
    state = document.beanie_state
    assert state.is_changed is True
    # the lost key is named with None; the write unsets it
    assert state.changes() == {"flag": None}
    assert document.beanie_state.has_pending_write is True
    await document.save_changes()
    assert len(sent) == 1
    row = await collection.find_one({"_id": document.id})
    assert "flag" not in row
    assert row["rating"] == 1
    assert state.is_changed is False


async def test_a_key_lost_inside_a_dict_is_named_as_none_and_the_dict_is_written(
    database, sent
):
    document = await NoteKeepingNulls(data={"k": None}).insert()
    collection = NoteKeepingNulls.get_pymongo_collection()
    document.data = {}
    assert document.beanie_state.changes() == {"data.k": None}
    await document.save_changes()
    assert (await collection.find_one({"_id": document.id}))["data"] == {}


async def test_a_field_that_became_none_is_removed_when_nulls_are_dropped(
    database,
    sent,
):
    document = await NoteDroppingNulls(rating=1).insert()
    collection = NoteDroppingNulls.get_pymongo_collection()
    document.rating = None
    await document.save_changes()
    assert "rating" not in await collection.find_one({"_id": document.id})
