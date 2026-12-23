"""What `saved_state` holds after a document was inserted, loaded by `get`,
`find_one` or `find`, replaced or saved: the stored form, no revision keys,
the generated id."""

import uuid
from decimal import Decimal

import pytest
from pydantic import BaseModel

from beanie import Document
from tests.support.database import init

pytestmark = pytest.mark.feature


class NotePart(BaseModel):
    num: int = 100
    label: str = "test"
    tags: list[int] = [1, 2, 3, 4, 5]


class Note(Document):
    first: int
    second: int
    part: NotePart

    class Settings:
        use_state_management = True


class KeptNote(Document):
    first: int
    second: int
    part: NotePart

    class Settings:
        use_state_management = True
        state_management_save_previous = True


class RevisedNote(Document):
    first: int
    second: int
    part: NotePart

    class Settings:
        use_revision = True
        use_state_management = True
        state_management_save_previous = True


class Reminder(Document):
    title: str = "x"
    memo: str | None = None

    class Settings:
        use_state_management = True
        use_revision = True


class NullFreeReminder(Document):
    title: str = "x"
    memo: str | None = None

    class Settings:
        use_state_management = True
        keep_nulls = False


class Price(Document):
    amount: Decimal
    surcharge: Decimal = Decimal(0)

    class Settings:
        use_revision = True
        use_state_management = True


@pytest.fixture
async def database():
    async with init(
        Note, KeptNote, RevisedNote, Price, Reminder, NullFreeReminder
    ) as database:
        yield database


@pytest.fixture
def stored_row():
    return {"first": 5, "second": 9, "part": NotePart().model_dump()}


async def test_a_decimal_field_survives_insert_and_query(database):
    await Price(amount=Decimal("27.35")).insert()
    docs = await Price.all().to_list()
    assert len(docs) == 1


async def test_a_loaded_document_seeds_saved_state_but_not_previous(
    database,
    stored_row,
):
    inserted = await Note(first=5, second=9, part=NotePart()).insert()
    doc = await Note.get(inserted.id)
    assert doc.beanie_state.saved_state == {**stored_row, "_id": inserted.id}
    assert doc.beanie_state.previous_saved_state is None


async def test_get_and_find_one_both_populate_saved_state(
    database, stored_row
):
    inserted = await Note(first=5, second=9, part=NotePart()).insert()
    expected = {**stored_row, "_id": inserted.id}

    by_get = await Note.get(inserted.id)
    assert by_get.beanie_state.saved_state == expected
    assert by_get.beanie_state.previous_saved_state is None

    by_find_one = await Note.find_one(Note.id == inserted.id)
    assert by_find_one.beanie_state.saved_state == expected
    assert by_find_one.beanie_state.previous_saved_state is None


async def test_find_many_populates_saved_state_on_every_result(database):
    docs = [Note(first=i, second=i + 1, part=NotePart()) for i in range(6)]
    await Note.insert_many(docs)

    found = await Note.find(Note.first > 2).to_list()

    assert found
    for doc in found:
        assert doc.beanie_state.saved_state is not None
        assert doc.beanie_state.previous_saved_state is None


async def test_insert_populates_saved_state_with_the_generated_id(
    database, stored_row
):
    doc = Note.model_validate(stored_row)
    assert doc.beanie_state.saved_state is None

    await doc.insert()

    saved_state = doc.beanie_state.saved_state
    assert saved_state["_id"] is not None
    saved_state_without_id = {
        key: value for key, value in saved_state.items() if key != "_id"
    }
    assert saved_state_without_id == stored_row


async def test_replace_refreshes_saved_state(database):
    doc = await Note(first=5, second=9, part=NotePart()).insert()
    doc.first = 713
    await doc.replace()

    assert doc.beanie_state.saved_state["first"] == 713
    assert doc.beanie_state.previous_saved_state is None


async def test_saved_and_previous_saved_state_never_carry_revision_fields(
    database,
):
    doc = await RevisedNote(first=5, second=9, part=NotePart()).insert()
    doc.first = 935
    await doc.replace()

    saved_state = doc.beanie_state.saved_state
    previous_saved_state = doc.beanie_state.previous_saved_state
    assert saved_state["first"] == 935
    assert previous_saved_state["first"] == 5

    for state_dict in (saved_state, previous_saved_state):
        assert state_dict.get("_revision_id") is None
        assert state_dict.get("previous_revision_id") is None


async def test_a_new_revision_id_alone_is_not_a_change(database):
    reminder = await Reminder().insert()
    reminder.beanie_revision_id = uuid.uuid4()
    assert reminder.beanie_state.is_changed is False
    assert "revision_id" not in reminder.beanie_state.saved_state


async def test_nulls_are_not_part_of_the_state_when_they_are_not_kept(
    database,
):
    reminder = await NullFreeReminder().insert()
    assert "memo" not in reminder.beanie_state.saved_state
    reminder.memo = None
    assert reminder.beanie_state.is_changed is False
    reminder.memo = "set"
    assert reminder.beanie_state.changes() == {"memo": "set"}
