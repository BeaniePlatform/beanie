"""The id of a document that is inserted: an id that is given is kept, an id
that Beanie makes is there before the insert hooks run, also in
`insert_many`, and a refused insert leaves the id on the object."""

from typing import Annotated

import pytest
from bson import ObjectId
from pymongo.errors import DuplicateKeyError

from beanie import Document
from beanie.actions import Insert, Save, before_event
from beanie.fields import BeanieObjectId, Indexed
from tests.support.database import init

pytestmark = pytest.mark.feature

SEEN_IDS: list[object] = []


class Note(Document):
    name: str = "x"

    @before_event(Insert, Save)
    def remember_the_id(self) -> None:
        SEEN_IDS.append(self.id)


class Voucher(Document):
    code: Annotated[str, Indexed(unique=True)] = "c"


@pytest.fixture
async def database():
    async with init(Note, Voucher) as database:
        SEEN_IDS.clear()
        yield database
    SEEN_IDS.clear()


async def test_insert_gives_the_id_before_the_hooks(database):
    note = Note()
    assert note.id is None

    await note.insert()

    assert isinstance(SEEN_IDS[0], ObjectId)
    assert SEEN_IDS[0] == note.id


async def test_insert_keeps_an_id_that_is_given(database):
    given = BeanieObjectId()

    note = await Note(id=given).insert()

    assert [given] == SEEN_IDS
    assert note.id == given


async def test_insert_many_gives_the_ids_before_the_hooks(database):
    batch = [Note(), Note()]

    await Note.insert_many(batch)

    assert [item.id for item in batch] == SEEN_IDS


async def test_a_refused_insert_keeps_an_id_that_is_not_in_the_database(
    database,
):
    await Voucher(code="same").insert()
    second = Voucher(code="same")

    with pytest.raises(DuplicateKeyError):
        await second.insert()

    assert isinstance(second.id, ObjectId)
    assert await Voucher.get(second.id) is None
