"""docs/odm/init.md "Views": a call that fails leaves a class that an earlier
`init_beanie` still holds as that call left it, so the main database of the
failed call is not known to the class afterwards."""

import pytest

from beanie import Document, View, init_beanie
from beanie.database import Database
from beanie.exceptions import DatabaseMismatchError, ViewChangedError
from tests.support.database import scratch_database

pytestmark = pytest.mark.feature


class Ledger(Document):
    entries: int = 0


class Stock(Document):
    quantity: int = 0


def make_low_stock_view(limit: int) -> type[View]:
    class LowStock(View):
        quantity: int

        class Settings:
            source = Stock
            pipeline = [{"$match": {"quantity": {"$lt": limit}}}]

    return LowStock


async def test_the_main_database_of_a_failed_call_is_not_known_to_a_class_an_earlier_call_holds():
    async with (
        scratch_database("kept_first") as first,
        scratch_database("kept_second") as second,
        scratch_database("kept_third") as third,
    ):
        stored = await init_beanie(
            database=second,
            document_models=[Stock, make_low_stock_view(5)],
        )
        await stored.close()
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

        with pytest.raises(DatabaseMismatchError):
            async with Database(third):
                await Ledger.find_all().to_list()
        await earlier.close()
