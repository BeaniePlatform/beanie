"""Feature tests: how many commands a `describe` costs the database."""

from collections.abc import AsyncIterator, Sequence
from typing import Any

import pytest
from pydantic import ConfigDict
from pymongo import monitoring
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from tests.support.database import init_on, scratch_database
from tests.support.mcp import LocalAssistant as _LocalAssistant

pytestmark = pytest.mark.feature


class OrdersRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "orders"


class CustomersRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "customers"


MODELS: tuple[type[Document], ...] = (
    OrdersRow,
    CustomersRow,
)


class LocalAssistant(_LocalAssistant):
    """The assistant of these tests: it serves the models above unless it is
    given others."""

    def __init__(
        self,
        db: AsyncDatabase[Any],
        *grant: Any,
        models: Sequence[type[Document]] = MODELS,
        **options: Any,
    ) -> None:
        super().__init__(db, *grant, models=models, **options)


class ListingLog(monitoring.CommandListener):
    """Counts the commands that list the collections of a database."""

    def __init__(self) -> None:
        self.listings = 0

    def started(self, event: monitoring.CommandStartedEvent) -> None:
        if event.command_name == "listCollections":
            self.listings += 1

    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        pass

    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        pass


@pytest.fixture
def listing() -> ListingLog:
    return ListingLog()


@pytest.fixture
async def shop(listing: ListingLog) -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("mcp_describe_trips", [listing]) as db:
        await init_on(db, *MODELS, skip_indexes=True)
        await db["orders"].insert_many([{"number": i} for i in range(3)])
        await db["customers"].insert_many([{"name": "ann"}])
        yield db


async def test_describe_without_arguments_lists_the_collections_once(
    shop: AsyncDatabase[Any], listing: ListingLog
) -> None:
    assistant = LocalAssistant(shop, "orders:view,query", "customers:view")
    await assistant.call(
        "saved",
        {
            "action": "save",
            "name": "all",
            "collection": "orders",
            "pipeline": [],
        },
    )
    listing.listings = 0
    answer = await assistant.call("describe", {})
    assert answer["ok"] is True
    assert [c["name"] for c in answer["collections"]] == [
        "customers",
        "orders",
    ]
    assert answer["saved"] == ["all"]
    assert listing.listings == 1
