"""docs/odm/init.md "What init_beanie returns" and "Several databases": the
last `init_beanie` of a class sets its default database and the earlier
database stays known to the class. What the process kept for a class (the
databases it was used with) goes when the result is closed or the call fails,
except for a class that a later call took over."""

import gc
import weakref

import pytest

from beanie import Document, View, init_beanie
from beanie.database import Database
from beanie.exceptions import DatabaseMismatchError, ViewChangedError
from tests.support.database import scratch_database

pytestmark = pytest.mark.feature


class Note(Document):
    text: str = ""


class Ledger(Document):
    entries: int = 0


class Stock(Document):
    quantity: int = 0


def make_low_stock_view(limit: int) -> type[View]:
    """The view `LowStock` with another limit: a database that stores the
    view with one limit refuses the call that declares another."""

    class LowStock(View):
        quantity: int

        class Settings:
            source = Stock
            pipeline = [{"$match": {"quantity": {"$lt": limit}}}]

    return LowStock


@pytest.fixture
async def first():
    async with scratch_database("known_first") as database:
        yield database


@pytest.fixture
async def second():
    async with scratch_database("known_second") as database:
        yield database


@pytest.fixture
async def third():
    async with scratch_database("known_third") as database:
        yield database


@pytest.fixture
async def fourth():
    async with scratch_database("known_fourth") as database:
        yield database


@pytest.fixture
async def stored_view(second):
    """`second` stores the view `LowStock` with the limit 5."""
    stored = await init_beanie(
        database=second,
        document_models=[Stock, make_low_stock_view(5)],
    )
    await stored.close()


async def read_in(database) -> list[Ledger]:
    async with Database(database):
        return await Ledger.find_all().to_list()


async def test_the_earlier_database_stays_known_after_a_second_init(
    first, second
):
    await init_beanie(database=first, document_models=[Note])
    result = await init_beanie(database=second, document_models=[Note])

    async with Database(first):
        await Note(text="old").insert()
        found = await Note.find_all().to_list()

    assert [note.text for note in found] == ["old"]
    assert (
        await first[Note.get_pymongo_collection().name].count_documents({})
        == 1
    )
    await result.close()


async def test_a_document_loaded_from_the_earlier_database_can_be_saved(
    first, second
):
    await init_beanie(database=first, document_models=[Note])
    await Note(text="old").insert()
    result = await init_beanie(database=second, document_models=[Note])

    async with Database(first):
        note = await Note.find_one()
        assert note is not None
        note.text = "changed"
        await note.save()

    stored = await first[Note.get_pymongo_collection().name].find_one()
    assert stored["text"] == "changed"
    await result.close()


async def test_a_closed_result_forgets_the_databases_its_classes_were_used_with(
    first, second
):
    result = await init_beanie(
        database=first, document_models=[Ledger], databases=[second]
    )
    assert await read_in(second) == []
    await result.close()

    again = await init_beanie(database=first, document_models=[Ledger])

    with pytest.raises(DatabaseMismatchError):
        await read_in(second)
    await again.close()


async def test_a_class_taken_over_by_a_later_init_keeps_its_databases(
    first, second
):
    earlier = await init_beanie(
        database=first, document_models=[Ledger], databases=[second]
    )
    later = await init_beanie(database=first, document_models=[Ledger])

    await earlier.close()

    assert await read_in(second) == []
    await later.close()


async def test_closing_the_later_init_first_leaves_the_databases_of_the_earlier(
    first, second
):
    earlier = await init_beanie(
        database=first, document_models=[Ledger], databases=[second]
    )
    later = await init_beanie(database=first, document_models=[Ledger])

    await later.close()

    assert await read_in(second) == []
    await earlier.close()


@pytest.mark.usefixtures("stored_view")
async def test_a_failure_in_an_extra_database_forgets_the_databases_of_the_call(
    first, second
):
    ready = await init_beanie(
        database=first,
        document_models=[Ledger, Stock, make_low_stock_view(5)],
        databases=[second],
    )
    assert await read_in(second) == []  # the extra database is known
    await ready.close()

    with pytest.raises(ViewChangedError):
        await init_beanie(
            database=first,
            document_models=[Ledger, Stock, make_low_stock_view(2)],
            databases=[second],
        )

    again = await init_beanie(database=first, document_models=[Ledger])
    with pytest.raises(DatabaseMismatchError):
        await read_in(second)
    await again.close()


@pytest.mark.usefixtures("stored_view")
async def test_a_failure_in_an_extra_database_leaves_the_databases_of_a_class_an_earlier_call_holds(
    first, second, third, fourth
):
    earlier = await init_beanie(
        database=first,
        document_models=[Ledger, Stock, make_low_stock_view(5)],
        databases=[second],
    )

    with pytest.raises(ViewChangedError):
        await init_beanie(
            database=third,
            document_models=[Ledger, Stock, make_low_stock_view(2)],
            databases=[second],
        )

    assert await read_in(second) == []  # still known to the earlier call
    with pytest.raises(DatabaseMismatchError):
        await read_in(fourth)  # and the classes still check their databases
    await earlier.close()


async def test_a_class_made_on_the_fly_is_freed_after_its_result_is_closed(
    first,
):
    made = type("Receipt", (Document,), {"__module__": __name__})
    result = await init_beanie(database=first, document_models=[made])
    await result.close()
    seen = weakref.ref(made)

    del made, result
    gc.collect()

    assert seen() is None
