"""A wrong update is refused at the call of `update()`, with a hint, as a
`BeanieError` (docs/odm/update.md, "Options"); the driver arguments of the
table reach the driver on an update of many documents, of one and of a queued
one."""

import pytest

from beanie import Document
from beanie.bulk import BulkWriter
from beanie.exceptions import BeanieError, UpdateError
from beanie.operators import Set
from beanie.queries import UpdateResponse
from tests.support.database import init, require_server_version

pytestmark = pytest.mark.contract


class Pet(Document):
    name: str = ""
    age: int = 0
    tags: list[dict[str, int | bool]] = []


@pytest.fixture
async def pets():
    async with init(Pet) as database:
        await Pet(name="a", age=1, tags=[{"n": 1, "on": False}]).insert()
        yield database


def refused(call, *, match, hint):
    with pytest.raises(UpdateError, match=match) as caught:
        call()
    assert isinstance(caught.value, BeanieError)
    assert hint in (caught.value.beanie_hint or "")


def test_an_update_with_no_change_is_refused(pets):
    refused(
        lambda: Pet.find(Pet.name == "a").update(),
        match="no change",
        hint="Set(",
    )


def test_an_empty_mapping_is_refused(pets):
    refused(
        lambda: Pet.find(Pet.name == "a").update({}),
        match="empty",
        hint="Set(",
    )


def test_a_mapping_with_a_key_without_a_dollar_is_refused(pets):
    refused(
        lambda: Pet.find(Pet.name == "a").update({"name": "x"}),
        match="'name'",
        hint='{"$set"',
    )


def test_the_same_refusal_for_find_one_and_update_many(pets):
    refused(
        lambda: Pet.find_one(Pet.name == "a").update({"name": "x"}),
        match="'name'",
        hint='{"$set"',
    )
    refused(
        lambda: Pet.find().update_many({"$set": 5}),
        match="'\\$set'",
        hint="mapping",
    )


def test_response_type_on_a_many_update_is_refused(pets):
    refused(
        lambda: Pet.find(Pet.name == "a").update(
            Set({Pet.age: 2}), response_type=UpdateResponse.NEW_DOCUMENT
        ),
        match="response_type",
        hint="find_one",
    )


def test_response_type_with_return_document_is_refused(pets):
    refused(
        lambda: Pet.find_one(Pet.name == "a").update(
            Set({Pet.age: 2}),
            response_type="NEW_DOCUMENT",
            return_document=True,
        ),
        match="return_document",
        hint="response_type",
    )


async def test_a_driver_argument_of_a_direct_update_goes_through(pets):
    await Pet.find(Pet.name == "a").update(
        Set({Pet.age: 5}), bypass_document_validation=True
    )
    assert (await Pet.find_one(Pet.name == "a")).age == 5


def test_an_empty_pipeline_is_refused(pets):
    refused(
        lambda: Pet.find(Pet.name == "a").update([]),
        match="empty pipeline",
        hint="Set(",
    )


def test_a_wrong_body_in_a_queued_update_is_refused_at_the_call(pets):
    refused(
        lambda: Pet.find_one(Pet.name == "a").update(
            {"name": "z"}, bulk_writer=BulkWriter()
        ),
        match="'name'",
        hint='{"$set"',
    )


def test_update_all_with_no_change_is_refused(pets):
    refused(lambda: Pet.update_all(), match="no change", hint="Set(")


def test_upsert_of_many_with_response_type_is_refused(pets):
    refused(
        lambda: Pet.find(Pet.name == "a").upsert(
            Set({Pet.age: 2}),
            on_insert=Pet(name="a"),
            response_type="NEW_DOCUMENT",
        ),
        match="response_type",
        hint="find_one",
    )


@pytest.mark.parametrize(
    "argument",
    [
        {"upsert": True},
        {"collation": {"locale": "en"}},
        {"hint": "_id_"},
        {"bypass_document_validation": True},
        {"let": {}},
        {"comment": "x"},
    ],
)
async def test_a_driver_argument_of_a_direct_many_update_reaches_the_driver(
    pets,
    argument,
):
    await Pet.find(Pet.name == "a").update(Set({Pet.age: 7}), **argument)
    assert (await Pet.find_one(Pet.name == "a")).age == 7


@pytest.mark.parametrize(
    "argument",
    [
        {"upsert": True},
        {"collation": {"locale": "en"}},
        {"hint": "_id_"},
    ],
)
async def test_a_driver_argument_of_a_queued_update_reaches_the_driver(
    pets,
    argument,
):
    async with BulkWriter() as writer:
        await Pet.find_one(Pet.name == "a").update(
            Set({Pet.age: 8}), bulk_writer=writer, **argument
        )
    assert (await Pet.find_one(Pet.name == "a")).age == 8


async def test_array_filters_of_a_many_update_reach_the_driver(pets):
    await Pet.find(Pet.name == "a").update(
        {"$set": {"tags.$[t].on": True}},
        array_filters=[{"t.n": 1}],
    )
    assert (await Pet.find_one(Pet.name == "a")).tags[0]["on"] is True


async def test_sort_and_projection_of_find_one_and_update_reach_the_driver(
    pets,
):
    """With response_type the update is `find_one_and_update`, which takes
    sort and projection; before, `projection` reached the driver and
    worked."""
    result = await Pet.find_one(Pet.name == "a").update(
        Set({Pet.age: 9}),
        response_type=UpdateResponse.NEW_DOCUMENT,
        sort={"age": 1},
        projection={"name": 1},
    )
    assert result.name == "a"
    assert (await Pet.find_one(Pet.name == "a")).age == 9


async def test_an_empty_call_after_a_change_is_allowed(pets):
    await Pet.find(Pet.name == "a").update(Set({Pet.age: 4})).update()
    assert (await Pet.find_one(Pet.name == "a")).age == 4


async def test_a_queued_update_of_one_applies_its_sort_as_a_driver_name(pets):
    await require_server_version(pets.client, (8, 0))
    await Pet(name="b", age=5).insert()
    async with BulkWriter() as writer:
        await Pet.find_one().update(
            Set({Pet.age: 0}), bulk_writer=writer, sort={"age": -1}
        )
    ages = [pet.age for pet in await Pet.find_all().sort("name").to_list()]
    assert ages == [1, 0]


@pytest.mark.parametrize(
    "argument",
    [
        {"projection": {"age": 1}},
        {"response_type": UpdateResponse.NEW_DOCUMENT},
        {"sort": [("age", 1)]},
    ],
    ids=["projection", "response_type", "sort_as_a_list"],
)
def test_what_a_queued_update_of_one_cannot_take_is_refused_at_the_call(
    pets,
    argument,
):
    # BEANI-2125: a queued update goes to UpdateOne of the driver, which has
    # no projection and nothing to give a document back; it takes sort as a
    # mapping only. Before, projection was a bare TypeError from the driver
    # when the update was awaited, a list sort a server error at commit, and
    # response_type was dropped without a word.
    refused(
        lambda: Pet.find_one(Pet.name == "a").update(
            Set({Pet.age: 2}), bulk_writer=BulkWriter(), **argument
        ),
        match=next(iter(argument)),
        hint="bulk_writer",
    )


async def test_a_queued_update_of_one_with_a_sort_mapping_still_runs(pets):
    await require_server_version(pets.client, (8, 0))
    async with BulkWriter() as writer:
        await Pet.find_one(Pet.name == "a").update(
            Set({Pet.age: 9}), bulk_writer=writer, sort={"age": 1}
        )
    assert (await Pet.find_one(Pet.name == "a")).age == 9


@pytest.mark.parametrize(
    "argument",
    [
        {"projection": {"age": 1}},
        {"response_type": UpdateResponse.NEW_DOCUMENT},
        {"sort": [("age", 1)]},
    ],
    ids=["projection", "response_type", "sort_as_a_list"],
)
def test_the_queue_is_checked_for_what_an_earlier_call_of_the_chain_gave(
    pets,
    argument,
):
    # BEANI-2125, found by the review: the queue came last in the chain, so
    # what an earlier update() gave reached the driver (a bare TypeError for
    # projection, a server error at commit for a list sort, a response_type
    # dropped without a word)
    refused(
        lambda: Pet.find_one(Pet.name == "a")
        .update(Set({Pet.age: 1}), **argument)
        .update(Set({Pet.age: 2}), bulk_writer=BulkWriter()),
        match=next(iter(argument)),
        hint="bulk_writer",
    )
