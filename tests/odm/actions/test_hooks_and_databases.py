"""A hook does not inherit the database of its document. The document still
remembers its database and `save()` goes back into it; a hook that needs that
database opens `async with Database(self.remembered_database())`. Without
an explicit database the hook writes where the caller is (the default
database)."""

import pytest

from beanie import Document
from beanie.actions import Save, ValidateOnSave, after_event, before_event
from beanie.database import Database, add_database
from tests.support.database import init

pytestmark = pytest.mark.feature


class Audit(Document):
    note: str = ""


class Customer(Document):
    name: str = ""
    explicit: bool = False

    @after_event(Save)
    async def audit(self):
        if self.explicit:
            async with Database(self.remembered_database()):
                await Audit(note=self.name).insert()
        else:
            await Audit(note=self.name).insert()


class Receipt(Document):
    name: str = ""

    @after_event(Save)
    async def audit(self):
        await Audit(note=self.name).insert()


class Shop(Document):
    name: str = ""

    @after_event(Save)
    async def change_the_receipt(self):
        # the hook works in a block of its own: the receipt it saves is of
        # that same database, so its hook runs in the block of THIS hook
        async with Database(self.remembered_database()):
            receipt = await Receipt.find_one()
            receipt.name = "changed"
            await receipt.save()


class Entry(Document):
    name: str = ""

    @before_event(ValidateOnSave)
    async def audit(self):
        await Audit(note=self.name).insert()


class Ledger(Document):
    name: str = ""

    @after_event(Save)
    async def write_many(self):
        # insert_many runs no wrapped method: its hooks run in the block
        async with Database(self.remembered_database()):
            await Entry.insert_many([Entry(name="m")])


MODELS = [Audit, Customer, Receipt, Shop, Entry, Ledger]


@pytest.fixture
async def two():
    """The default database and a second one `a` with the same models."""
    async with init(*MODELS) as thrown:
        other = thrown.client[thrown.name + "_a"]
        await add_database(other, document_models=MODELS)
        yield thrown.database, other
        await thrown.client.drop_database(other.name)


async def loaded_from_a(a, explicit):
    async with Database(a):
        await Customer(name="c", explicit=explicit).insert()
        return await Customer.find_one()


async def test_a_hook_without_a_database_writes_where_the_caller_is(two):
    default, a = two
    customer = await loaded_from_a(a, explicit=False)

    customer.name = "changed"
    await customer.save()  # outside the block: goes back into `a`

    assert await a["Customer"].count_documents({}) == 1
    # the hook did not inherit `a`: its row is in the default database
    assert await a["Audit"].count_documents({}) == 0
    assert await default["Audit"].count_documents({}) == 1


async def test_a_hook_with_the_database_of_the_document_writes_there(two):
    default, a = two
    customer = await loaded_from_a(a, explicit=True)

    customer.name = "changed"
    await customer.save()

    assert await a["Audit"].count_documents({}) == 1
    assert await default["Audit"].count_documents({}) == 0


async def test_a_hook_of_a_hook_runs_in_the_block_of_the_hook_that_saves(two):
    default, a = two
    async with Database(a):
        await Receipt(name="c").insert()
        await Shop(name="p").insert()
        shop = await Shop.find_one()

    shop.name = "changed"
    # outside the block, the caller is the default database
    await shop.save()

    # the hook of the receipt runs in the block `a` of the shop's hook
    assert await a["Audit"].count_documents({}) == 1
    assert await default["Audit"].count_documents({}) == 0


async def test_a_hook_in_its_own_block_gives_that_block_to_an_unwrapped_call(
    two,
):
    default, a = two
    async with Database(a):
        await Ledger(name="p").insert()
        ledger = await Ledger.find_one()
    await a["Audit"].delete_many({})
    await default["Audit"].delete_many({})

    ledger.name = "changed"
    await ledger.save()

    assert await a["Audit"].count_documents({}) == 1
    assert await default["Audit"].count_documents({}) == 0
