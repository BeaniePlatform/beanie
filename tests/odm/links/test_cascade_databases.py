"""Several databases (row L19): the database of a `use_database` block and
of the linked documents with insert_many and WRITE."""

import pytest
from pydantic import Field

from beanie import Document
from beanie.actions import Insert, before_event
from beanie.bulk import BulkWriter
from beanie.database import Database, add_database
from beanie.fields import Link, WriteRules
from tests.support.database import init

pytestmark = pytest.mark.feature


INSERTED: list[str] = []


class Part(Document):
    name: str = ""

    @before_event(Insert)
    def note_insert(self):
        INSERTED.append(self.name)


class Whole(Document):
    n: int = 0
    part: Link[Part] | None = None
    parts: list[Link[Part]] = Field(default_factory=list)


@pytest.fixture
async def two():
    async with init(Part, Whole) as main:
        other = main.client[main.name + "_other"]
        await add_database(other, document_models=[Part, Whole])
        yield main.database, other
        await main.client.drop_database(other.name)


async def counts(database):
    return (
        await database["Part"].count_documents({}),
        await database["Whole"].count_documents({}),
    )


async def test_owner_and_linked_made_in_a_block_go_to_that_database(two):
    main, other = two
    async with Database(other):
        wholes = [
            Whole(n=1, part=Part(name="a")),
            Whole(n=2, part=Part(name="b")),
        ]
        await Whole.insert_many(wholes, link_rule=WriteRules.WRITE)
    assert await counts(other) == (2, 2)
    assert await counts(main) == (0, 0)


async def test_the_default_database_without_a_block(two):
    main, other = two
    await Whole.insert_many(
        [Whole(n=1, part=Part(name="a"))], link_rule=WriteRules.WRITE
    )
    assert await counts(main) == (1, 1)
    assert await counts(other) == (0, 0)


async def test_an_object_after_insert_many_in_a_block_saves_into_the_block(
    two,
):
    main, other = two
    async with Database(other):
        items = [Whole(n=1), Whole(n=2)]
        await Whole.insert_many(items)
    items[0].n = 10
    await items[0].save()
    assert await counts(other) == (0, 2)
    assert await counts(main) == (0, 0)
    assert items[0].id is not None
    stored = await other["Whole"].find_one({"_id": items[0].id})
    assert stored["n"] == 10


async def test_linked_made_in_a_block_owner_outside_follows_the_call(two):
    main, other = two
    async with Database(other):
        part = Part(name="a")
        single = Part(name="b")
    await Whole.insert_many(
        [Whole(n=1, part=part)], link_rule=WriteRules.WRITE
    )
    await Whole(n=2, part=single).insert(link_rule=WriteRules.WRITE)
    # an object that was only made in a block has no database yet: the
    # linked documents go where the owner goes, as with insert()
    assert await counts(main) == (2, 2)
    assert await counts(other) == (0, 0)


async def test_a_queued_insert_looks_for_the_link_in_the_writer_database(two):
    main, other = two
    async with Database(other):
        part = await Part(name="stored").insert()
        writer = BulkWriter()
    INSERTED.clear()

    await Whole(part=Part(id=part.id, name="forged")).insert(
        link_rule=WriteRules.WRITE, bulk_writer=writer
    )
    await writer.commit()

    assert INSERTED == []
    assert await counts(other) == (1, 1)
    assert await counts(main) == (0, 0)
