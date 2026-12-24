"""The text `id` as a key of a dict filter or update is refused, as
`sort("id")` is (docs/odm/find.md, "Which name to write")."""

from typing import Any

import pytest
from bson import ObjectId
from pydantic import BaseModel, Field
from pymongo.errors import OperationFailure

from beanie import Document
from beanie.exceptions import QueryError
from beanie.operators import Set
from beanie.queries import OnError
from tests.support.database import init

pytestmark = pytest.mark.feature


class Note(Document):
    text: str = ""
    count_of_views: int = 0


class TextOnly(BaseModel):
    text: str


class Ticket(Document):
    ident: int = Field(default=0, alias="id")


@pytest.fixture
async def database():
    async with init(Note, Ticket) as database:
        await Note(text="a").insert()
        await Ticket(id=7).insert()
        yield database


def assert_id_refused(error: QueryError) -> None:
    assert "'id" in str(error)
    assert "stored as '_id'" in str(error)
    assert error.beanie_hint is not None
    assert "'_id'" in error.beanie_hint


async def raw_rows() -> list[dict[str, Any]]:
    return await Note.beanie_model.pymongo_collection().find().to_list()


@pytest.mark.parametrize(
    "criterion",
    [
        {"id": ObjectId()},
        {"id.part": 1},
        {"$or": [{"text": "a"}, {"id": 1}]},
        {"$and": [{"$or": [{"id": 1}]}]},
        {"$nor": [{"id": 1}]},
    ],
)
@pytest.mark.parametrize(
    "read",
    [
        lambda c: Note.find(c).to_list(),
        lambda c: Note.find_many(c).to_list(),
        lambda c: Note.find_one(c),
        lambda c: Note.find().find(c).to_list(),
        lambda c: Note.find(c).count(),
        lambda c: Note.find(c).exists(),
    ],
)
async def test_a_dict_filter_with_the_key_id_is_refused(
    database, read, criterion
):
    with pytest.raises(QueryError) as caught:
        await read(criterion)
    assert_id_refused(caught.value)


async def test_a_delete_with_the_key_id_is_refused_and_keeps_the_rows(
    database,
):
    for delete in (
        lambda: Note.find({"id": 1}).delete(),
        lambda: Note.find_one({"id": 1}).delete(),
    ):
        with pytest.raises(QueryError) as caught:
            await delete()
        assert_id_refused(caught.value)
    assert len(await raw_rows()) == 1


@pytest.mark.parametrize(
    "change",
    [
        {"$set": {"id": 1}},
        {"$unset": {"id": ""}},
        {"$inc": {"id": 1}},
        {"$rename": {"text": "id"}},
        Set({"id": 1}),
        [{"$set": {"id": 1}}],
        [{"$unset": "id"}],
    ],
)
@pytest.mark.parametrize(
    "write",
    [
        lambda c: Note.find_all().update(c),
        lambda c: Note.find_one(Note.text == "a").update(c),
        lambda c: Note.find_one(Note.text == "a").upsert(c, on_insert=Note()),
    ],
)
async def test_a_query_update_of_the_key_id_is_refused_and_writes_nothing(
    database, write, change
):
    before = await raw_rows()
    with pytest.raises(QueryError) as caught:
        await write(change)
    assert_id_refused(caught.value)
    assert await raw_rows() == before


@pytest.mark.parametrize(
    "write",
    [
        lambda note: note.set({"id": ObjectId()}),
        lambda note: note.inc({"id": 1}),
        lambda note: note.update({"$unset": {"id": ""}}),
        lambda note: note.update([{"$set": {"id": 1}}]),
    ],
)
async def test_a_document_update_of_the_key_id_says_the_stored_name(
    database, write
):
    note = await Note.find_one(Note.text == "a")
    before = await raw_rows()
    with pytest.raises(QueryError) as caught:
        await write(note)
    assert_id_refused(caught.value)
    assert await raw_rows() == before


async def test_an_upsert_of_a_new_document_is_refused_before_the_insert(
    database,
):
    note = Note(text="new")
    with pytest.raises(QueryError) as caught:
        await note.update({"$set": {"id": 1}}, upsert=True)
    assert_id_refused(caught.value)
    assert len(await raw_rows()) == 1


async def test_a_field_stored_as_id_keeps_the_key(database):
    assert await Ticket.find({"id": 7}).count() == 1
    await Ticket.find_all().update({"$set": {"id": 8}})
    assert await Ticket.find_one({"id": 8}) is not None


async def test_other_keys_and_the_value_id_are_sent_as_written(database):
    assert await Note.find({"text": "id"}).count() == 0
    assert await Note.find({"identity": 1}).count() == 0
    assert await Note.find({"nested.id": 1}).count() == 0
    assert await Note.find({"_id": {"$exists": True}}).count() == 1


async def test_a_part_of_or_that_is_no_dict_is_left_to_the_server(database):
    with pytest.raises(OperationFailure):
        await Note.find({"$or": [1]}).to_list()


class Animal(Document):
    name: str = ""

    class Settings:
        is_root = True


class Dog(Animal):
    tag: int = Field(default=0, alias="id")


async def test_a_child_that_stores_id_keeps_the_key_with_children():
    async with init(Animal, Dog):
        await Dog(name="d", id=7).insert()
        query = Animal.find({"id": 7}, with_children=True)
        assert await query.count() == 1
        assert await Animal.find_one({"id": 7}, with_children=True)
        rows = await Animal.find(with_children=True).sort("id").to_list()
        assert len(rows) == 1
        assert await Animal.find_one(with_children=True, sort="id")
        await Animal.find(with_children=True).update({"$set": {"id": 8}})
        await Animal.find_one(with_children=True).update({"$inc": {"id": 1}})
        assert await Animal.find({"id": 9}, with_children=True).count() == 1
        with pytest.raises(QueryError) as caught:
            await Animal.find({"id": 9}).to_list()
        assert_id_refused(caught.value)


@pytest.mark.parametrize(
    "read",
    [
        lambda: Animal.find(sort="id", with_children=True).to_list(),
        lambda: Animal.find_all(sort="id", with_children=True).to_list(),
        lambda: Animal.find().find(sort="id", with_children=True).to_list(),
        lambda: Animal.find(with_children=True).sort("id").to_list(),
        lambda: Animal.find(with_children=True).distinct("id"),
    ],
)
async def test_the_keyword_and_the_method_forms_see_the_children(read):
    async with init(Animal, Dog):
        await Dog(name="d", id=7).insert()
        assert len(await read()) == 1


@pytest.mark.parametrize(
    "read",
    [
        lambda: Animal.find().distinct("id", with_children=True),
        lambda: Animal.find_all().distinct("id", with_children=True),
    ],
)
async def test_distinct_reads_the_names_of_the_scope_it_is_given(read):
    async with init(Animal, Dog):
        await Dog(name="d", id=7).insert()
        assert await read() == [7]


async def test_distinct_without_children_refuses_the_id_again():
    async with init(Animal, Dog):
        await Dog(name="d", id=7).insert()
        query = Animal.find(with_children=True)
        with pytest.raises(QueryError, match="stored as '_id'"):
            await query.distinct("id", with_children=False)


async def test_a_step_that_projects_a_raw_query_takes_on_error():
    async with init(Note):
        await Note(text="a").insert()
        rows = await (
            Note.find()
            .raw()
            .find(projection_model=TextOnly, on_error=OnError.COLLECT)
            .to_list()
        )
        assert [row.text for row in rows.documents] == ["a"]
        assert rows.errors == []
