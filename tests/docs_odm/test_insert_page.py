"""docs/odm/insert.md: the examples of the page, with the results that the
page promises."""

from typing import Annotated

import pytest
from pymongo.errors import BulkWriteError, DuplicateKeyError

from beanie import Document
from beanie.actions import (
    Before,
    Insert,
    SkipActionsOn,
    after_event,
    before_event,
)
from beanie.bulk import BulkWriter
from beanie.exceptions import BeanieError, QueryError
from beanie.fields import Indexed, Link, WriteRules
from tests.support.process import REPOSITORY

TRACE: list[str] = []


class IpProduct(Document):
    name: Annotated[str, Indexed(unique=True)]
    price: float

    class Settings:
        name = "doc_ip_product"

    @before_event(Insert)
    def _before(self):
        TRACE.append(f"before {self.name}")

    @after_event(Insert)
    def _after(self):
        TRACE.append(f"after {self.name}")


class IpGuarded(Document):
    name: str

    class Settings:
        name = "doc_ip_guarded"

    @before_event(Insert)
    def _check(self):
        if self.name == "bad":
            raise RuntimeError("stop")


class IpCustomer(Document):
    name: str

    class Settings:
        name = "doc_ip_customer"


class IpOrder(Document):
    number: int
    customer: Link[IpCustomer]

    class Settings:
        name = "doc_ip_order"


@pytest.fixture
async def world(fresh):
    TRACE.clear()
    return await fresh(IpProduct, IpGuarded, IpCustomer, IpOrder)


async def rows(world, collection="doc_ip_product"):
    return await world[collection].find().to_list()


async def test_insert_fills_the_id_and_returns_the_document(world):
    product = IpProduct(name="Tony's", price=5.95)
    assert product.id is None
    returned = await product.insert()
    assert returned is product
    assert product.id is not None
    assert len(await rows(world)) == 1


async def test_create_and_insert_one_do_the_same(world):
    made = await IpProduct(name="a", price=1).create()
    one = await IpProduct.insert_one(IpProduct(name="b", price=2))
    assert made.id is not None
    assert one.id is not None
    assert len(await rows(world)) == 2


async def test_a_unique_index_breaks_the_write_and_nothing_is_written(world):
    await IpProduct(name="a", price=1).insert()
    with pytest.raises(DuplicateKeyError):
        await IpProduct(name="a", price=2).insert()
    assert len(await rows(world)) == 1


async def test_insert_many_sets_the_ids_in_the_order_of_the_list(world):
    products = [IpProduct(name=f"Item {i}", price=i) for i in range(3)]
    result = await IpProduct.insert_many(products)
    assert result.inserted_ids == [product.id for product in products]
    assert len(await rows(world)) == 3


async def test_insert_many_runs_before_actions_first_then_after_actions(
    world,
):
    products = [IpProduct(name=n, price=1) for n in "ab"]
    await IpProduct.insert_many(products)
    assert TRACE == ["before a", "before b", "after a", "after b"]


async def test_an_error_in_a_before_action_sends_nothing(world):
    products = [IpGuarded(name=n) for n in ("a", "bad", "c")]
    with pytest.raises(RuntimeError):
        await IpGuarded.insert_many(products)
    assert await rows(world, "doc_ip_guarded") == []


async def test_a_shared_linked_document_is_written_once(world):
    ann = IpCustomer(name="Ann")
    orders = [
        IpOrder(number=1, customer=ann),
        IpOrder(number=2, customer=ann),
    ]
    await IpOrder.insert_many(orders, link_rule=WriteRules.WRITE)
    assert len(await rows(world, "doc_ip_customer")) == 1
    assert len(await rows(world, "doc_ip_order")) == 2


async def test_skip_actions_and_skip_actions_on_cannot_go_together(world):
    product = IpProduct(name="a", price=1)
    with pytest.raises(QueryError):
        await product.insert(
            skip_actions=[Before],
            skip_actions_on=SkipActionsOn.OWNER,
        )
    assert await rows(world) == []


async def test_the_skip_options_skip_actions(world):
    await IpProduct(name="a", price=1).insert(skip_actions=[Before])
    assert TRACE == ["after a"]
    TRACE.clear()
    await IpProduct.insert_many(
        [IpProduct(name="b", price=1)],
        skip_actions_on=SkipActionsOn.OWNER_AND_LINKS,
    )
    assert TRACE == []


async def test_an_ordered_failure_keeps_the_documents_before_it(world):
    await IpProduct(name="b", price=0).insert()
    products = [IpProduct(name=n, price=1) for n in ("a", "b", "c")]
    with pytest.raises(BulkWriteError):
        await IpProduct.insert_many(products)
    names = sorted(row["name"] for row in await rows(world))
    assert names == ["a", "b"]


async def test_bulk_writer_sends_everything_at_the_end_of_the_block(world):
    async with BulkWriter() as writer:
        await IpProduct.insert_one(
            IpProduct(name="A", price=1), bulk_writer=writer
        )
        await IpProduct.insert_one(
            IpProduct(name="B", price=2), bulk_writer=writer
        )
        assert await rows(world) == []
    assert len(await rows(world)) == 2


async def test_bulk_writer_sends_nothing_when_the_block_raises(world):
    async def block_that_fails():
        async with BulkWriter() as writer:
            await IpProduct.insert_one(
                IpProduct(name="A", price=1), bulk_writer=writer
            )
            raise RuntimeError("stop")

    with pytest.raises(RuntimeError):
        await block_that_fails()
    assert await rows(world) == []


async def test_commit_by_hand_and_a_second_commit_sends_nothing(world):
    writer = BulkWriter()
    empty = await writer.commit()
    assert empty is not None
    product = IpProduct(name="A", price=1)
    await IpProduct.insert_one(product, bulk_writer=writer)
    assert product.id is not None  # set now, the row is not written yet
    assert await rows(world) == []
    await writer.commit()
    assert len(await rows(world)) == 1
    again = await writer.commit()
    assert again is not None
    assert len(await rows(world)) == 1


async def test_a_session_with_a_queued_call_is_refused(world):
    writer = BulkWriter()
    async with world.client.start_session() as session:
        with pytest.raises(BeanieError):
            await IpProduct.insert_one(
                IpProduct(name="A", price=1),
                bulk_writer=writer,
                session=session,
            )
    await writer.commit()
    assert await rows(world) == []


async def test_a_cascade_with_a_writer_is_queued_until_commit(world):
    ann = IpCustomer(name="Ann")
    order = IpOrder(number=1, customer=ann)
    writer = BulkWriter()
    await order.save(link_rule=WriteRules.WRITE, bulk_writer=writer)
    assert ann.id is not None
    assert order.id is not None
    assert await rows(world, "doc_ip_customer") == []
    assert await rows(world, "doc_ip_order") == []
    await writer.commit()
    assert len(await rows(world, "doc_ip_customer")) == 1
    assert len(await rows(world, "doc_ip_order")) == 1


async def test_single_collection_upsert_populates_upserted_ids_and_docs_match(
    world,
):
    async with BulkWriter() as writer:
        await IpProduct.find_one(IpProduct.name == "Upserted").update(
            {"$set": {"name": "Upserted", "price": 9.5}},
            upsert=True,
            bulk_writer=writer,
        )
        result = await writer.commit()
    assert result is not None
    assert result.upserted_count == 1
    assert 0 in result.upserted_ids
    stored = await IpProduct.find_one(IpProduct.name == "Upserted")
    assert stored is not None
    assert result.upserted_ids[0] == stored.id
    page = " ".join(
        (REPOSITORY / "docs" / "odm" / "insert.md")
        .read_text(encoding="utf8")
        .split()
    )
    assert "only for several collections" not in page
    assert (
        "the id of each upserted row by the place of its operation in the queue"
        in page
    )


async def test_document_bulk_writer_options_and_discard_lifecycle_documented(
    world,
):
    async with IpProduct.bulk_writer(
        bypass_document_validation=True,
        comment="insert-page-doc-check",
    ) as writer:
        await IpProduct.insert_one(
            IpProduct(name="DocBulk", price=3.5), bulk_writer=writer
        )
    stored = await IpProduct.find_one(IpProduct.name == "DocBulk")
    assert stored is not None
    assert stored.price == 3.5

    raw = (REPOSITORY / "docs" / "odm" / "insert.md").read_text(
        encoding="utf8"
    )
    bulk_section = raw.split("## Many writes in one request", 1)[1].split(
        "## What `insert_many()` and a writer skip", 1
    )[0]
    assert ".bulk_writer(" in bulk_section
    assert "bypass_document_validation" in bulk_section
    assert "comment" in bulk_section
    assert "lifecycle" in bulk_section.lower()
    assert "operations.clear()" in bulk_section
