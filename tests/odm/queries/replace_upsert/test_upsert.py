"""`upsert(..., on_insert=doc)` (docs/odm/update.md, "Insert if nothing
matches"): the answer is always a `WriterResult` (with `upserted_id` set to the
inserted document's id when none matched, unless `response_type` returns a
matched document); `on_insert` must be a document of the model, refused at the
call; a bulk writer queues a plain update but not an upsert."""

from typing import Any

import pytest
from pymongo.results import UpdateResult

from beanie import Document
from beanie.bulk import BulkWriter, WriterResult
from beanie.exceptions import UpdateError
from beanie.operators import Set
from tests.support.database import init

pytestmark = pytest.mark.feature


class Upserted(Document):
    name: str
    number: int = 0


class Other(Document):
    name: str


@pytest.fixture
async def database():
    async with init(Upserted, Other) as database:
        yield database


def query(many, name):
    if many:
        return Upserted.find(Upserted.name == name)
    return Upserted.find_one(Upserted.name == name)


@pytest.mark.parametrize("many", [True, False])
async def test_a_match_gives_the_update_result(database, many):
    await Upserted(name="a").insert()

    result = await query(many, "a").upsert(
        Set({Upserted.number: 7}), on_insert=Upserted(name="a", number=7)
    )

    assert isinstance(result.raw, UpdateResult)
    assert result.matched_count == 1


@pytest.mark.parametrize("many", [True, False])
async def test_no_match_inserts_and_gives_writer_result_with_upserted_id(
    database, many
):
    on_insert = Upserted(name="q", number=3)
    result = await query(many, "q").upsert(
        Set({Upserted.number: 7}), on_insert=on_insert
    )

    assert isinstance(result, WriterResult)
    assert result.matched_count == 0
    assert result.modified_count == 0
    assert result.upserted_id == on_insert.id
    assert on_insert.id is not None
    stored = await Upserted.find_one(Upserted.name == "q")
    assert stored is not None
    assert stored.id == result.upserted_id
    assert stored.number == 3


@pytest.mark.parametrize("many", [True, False])
async def test_a_match_does_not_insert_the_on_insert_document(database, many):
    await Upserted(name="a").insert()

    await query(many, "a").upsert(
        Set({Upserted.number: 7}), on_insert=Upserted(name="new", number=1)
    )

    assert [d.name for d in await Upserted.find_all().to_list()] == ["a"]


async def test_upsert_with_a_response_type_gives_the_document_on_a_match(
    database,
):
    await Upserted(name="a").insert()

    result = await Upserted.find_one(Upserted.name == "a").upsert(
        Set({Upserted.number: 7}),
        on_insert=Upserted(name="new"),
        response_type="NEW_DOCUMENT",
    )

    assert isinstance(result, Upserted)
    assert result.number == 7
    assert await Upserted.find(Upserted.name == "new").count() == 0


@pytest.mark.parametrize("response_type", ["NEW_DOCUMENT", "OLD_DOCUMENT"])
async def test_upsert_with_response_type_gives_writer_result_on_no_match(
    database, response_type
):
    on_insert = Upserted(name="fresh", number=5)
    result = await Upserted.find_one(Upserted.name == "fresh").upsert(
        Set({Upserted.number: 7}),
        on_insert=on_insert,
        response_type=response_type,
    )

    assert isinstance(result, WriterResult)
    assert result.matched_count == 0
    assert result.modified_count == 0
    assert result.upserted_id == on_insert.id
    assert on_insert.id is not None
    stored = await Upserted.find_one(Upserted.name == "fresh")
    assert stored is not None
    assert stored.number == 5


@pytest.mark.parametrize("many", [True, False])
@pytest.mark.parametrize(
    "bad",
    [None, {"name": "x"}, Other(name="x")],
    ids=["none", "dict", "other"],
)
def test_an_on_insert_that_is_not_a_document_of_the_model_is_refused(
    database, many, bad
):
    value: Any = bad
    with pytest.raises(UpdateError, match="on_insert"):
        query(many, "x").upsert(Set({Upserted.number: 1}), on_insert=value)


async def test_a_refused_on_insert_writes_nothing(database):
    value: Any = None
    await Upserted(name="a").insert()
    with pytest.raises(UpdateError):
        Upserted.find(Upserted.name == "a").upsert(
            Set({Upserted.number: 5}), on_insert=value
        )
    stored = await Upserted.find_one(Upserted.name == "a")
    assert stored.number == 0


async def test_plain_update_with_a_writer_still_queues(database):
    await Upserted(name="a", number=1).insert()
    async with BulkWriter() as writer:
        await Upserted.find_one(Upserted.name == "a").update(
            {"$set": {"number": 7}}, bulk_writer=writer
        )
    assert (await Upserted.find_one(Upserted.name == "a")).number == 7


async def test_upsert_without_a_writer_still_inserts(database):
    await Upserted(name="a", number=1).insert()
    await Upserted.find_one(Upserted.name == "new").upsert(
        {"$set": {"number": 1}}, on_insert=Upserted(name="new", number=3)
    )
    assert await Upserted.find_all().count() == 2
