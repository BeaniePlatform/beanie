"""`FindOne` stores `sort` and `skip` in `spec.cut`, the same way `FindMany`
does: chained sorts merge and refuse repeated fields, `skip=0` is not set so
it does not force a two-step write or refuse a `BulkWriter`, non-zero `skip`
and `sort` each independently trigger two-step writes and refuse `BulkWriter`,
and `fetch_links`, `count()`, and `exists()` honor `spec.cut`."""

import pytest

from beanie import Document
from beanie.bulk import BulkWriter
from beanie.exceptions import QueryError
from beanie.fields import Link
from beanie.queries import SortDirection
from tests.support.database import init

pytestmark = pytest.mark.feature


class Publisher(Document):
    label: str


class CatalogEntry(Document):
    title: str
    price: int
    group: str
    publisher: Link[Publisher] | None = None


@pytest.fixture
async def database():
    async with init(Publisher, CatalogEntry) as database:
        north = await Publisher(label="north").insert()
        south = await Publisher(label="south").insert()
        await CatalogEntry.insert_many(
            [
                CatalogEntry(
                    title="alpha", price=30, group="books", publisher=north
                ),
                CatalogEntry(
                    title="beta", price=10, group="books", publisher=south
                ),
                CatalogEntry(
                    title="gamma", price=20, group="music", publisher=north
                ),
                CatalogEntry(
                    title="delta", price=40, group="music", publisher=south
                ),
            ]
        )
        yield database


async def test_find_one_sort_and_skip_live_in_spec_cut_not_pymongo_kwargs(
    database,
):
    query = CatalogEntry.find_one(sort="price", skip=2)

    assert query.spec.cut.sort == (("price", SortDirection.ASCENDING),)
    assert query.spec.cut.skip == 2
    assert "sort" not in query.pymongo_kwargs
    assert "skip" not in query.pymongo_kwargs
    found = await query
    assert found is not None
    assert found.title == "alpha"


async def test_find_one_refuses_repeated_sort_field_when_chained(database):
    first = await CatalogEntry.find_one(sort="price")
    assert first is not None
    assert first.title == "beta"

    with pytest.raises(QueryError) as caught:
        CatalogEntry.find_one(sort="price").find_one(sort="-price")

    assert "price" in str(caught.value)
    assert caught.value.beanie_hint


async def test_find_one_merges_chained_sort_keys(database):
    found = await CatalogEntry.find_one(sort="group").find_one(sort="-price")

    assert found is not None
    assert found.title == "alpha"


async def test_find_one_reads_with_sort_and_skip(database):
    second = await CatalogEntry.find_one(sort="price", skip=1)
    top = await CatalogEntry.find_one(sort="-price", skip=0)

    assert second is not None
    assert second.title == "gamma"
    assert top is not None
    assert top.title == "delta"


async def test_find_one_with_fetch_links_honors_sort_and_skip(database):
    found = await CatalogEntry.find_one(sort="price", skip=1, fetch_links=True)

    assert found is not None
    assert found.title == "gamma"
    assert isinstance(found.publisher, Publisher)
    assert found.publisher.label == "north"


async def test_find_one_count_and_exists_honor_spec_cut(database):
    assert await CatalogEntry.find_one(sort="price", skip=2).count() == 2
    assert await CatalogEntry.find_one(skip=3).exists() is True
    assert await CatalogEntry.find_one(skip=4).exists() is False


async def test_find_one_skip_zero_allows_bulk_writer_update(database):
    async with BulkWriter() as writer:
        await CatalogEntry.find_one(
            CatalogEntry.title == "alpha", skip=0
        ).update({"$set": {"price": 99}}, bulk_writer=writer)

    updated = await CatalogEntry.find_one(CatalogEntry.title == "alpha")
    assert updated is not None
    assert updated.price == 99


async def test_find_one_sort_alone_refuses_bulk_writer_and_updates_target(
    database,
):
    async with BulkWriter() as writer:
        with pytest.raises(QueryError, match="two steps") as caught:
            CatalogEntry.find_one(sort="-price").update(
                {"$set": {"price": 450}}, bulk_writer=writer
            )
        assert caught.value.beanie_hint

    await CatalogEntry.find_one(sort="-price").update({"$set": {"price": 450}})

    updated = await CatalogEntry.find_one(CatalogEntry.title == "delta")
    assert updated is not None
    assert updated.price == 450


async def test_find_one_skip_alone_refuses_bulk_writer_and_updates_target(
    database,
):
    async with BulkWriter() as writer:
        with pytest.raises(QueryError, match="two steps") as caught:
            CatalogEntry.find_one(skip=1).update(
                {"$set": {"price": 500}}, bulk_writer=writer
            )
        assert caught.value.beanie_hint

    result = await CatalogEntry.find_one(skip=1).update(
        {"$set": {"price": 500}}
    )
    assert result.modified_count == 1
    matching = await CatalogEntry.find(CatalogEntry.price == 500).to_list()
    assert len(matching) == 1
