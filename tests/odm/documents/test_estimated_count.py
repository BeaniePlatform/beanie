"""`Document.estimated_count(max_time_ms=..., **pymongo_kwargs)`: fast
collection-metadata count following the active database context and forwarding
driver options."""

import pytest
from pymongo import monitoring

from beanie import Document
from beanie.exceptions import CollectionNotInitializedError, QueryError
from tests.support.database import (
    init,
    init_on,
    scratch_database,
    unique_database_name,
)

pytestmark = pytest.mark.feature


class Ticket(Document):
    subject: str


class UninitializedTicket(Document):
    subject: str


class CountCommandListener(monitoring.CommandListener):
    def __init__(self) -> None:
        self.database: str | None = None
        self.commands: list[dict] = []

    def started(self, event: monitoring.CommandStartedEvent) -> None:
        if event.database_name != self.database:
            return
        if event.command_name == "count":
            self.commands.append(dict(event.command))

    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        pass

    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        pass


async def test_estimated_count_returns_collection_metadata_count():
    async with init(Ticket):
        assert await Ticket.estimated_count() == 0
        await Ticket.insert_many(
            [Ticket(subject=f"issue-{index}") for index in range(4)]
        )
        assert await Ticket.estimated_count() == 4


async def test_estimated_count_follows_active_database_context():
    async with scratch_database("est_main") as main_db:
        client = main_db.client
        eu_db = client[unique_database_name("est_eu")]
        try:
            await init_on(main_db, Ticket, databases={"eu": eu_db})
            await Ticket(subject="main-1").insert()
            with Ticket.beanie_model.database("eu"):
                await Ticket.insert_many(
                    [Ticket(subject="eu-1"), Ticket(subject="eu-2")]
                )
                assert await Ticket.estimated_count() == 2

            assert await Ticket.estimated_count() == 1
        finally:
            await client.drop_database(eu_db.name)


async def test_estimated_count_forwards_max_time_ms_and_pymongo_kwargs():
    listener = CountCommandListener()
    async with scratch_database("est_opts", listeners=(listener,)) as raw_db:
        await init_on(raw_db, Ticket)
        await Ticket(subject="one").insert()
        listener.database = raw_db.name
        listener.commands.clear()

        total = await Ticket.estimated_count(
            max_time_ms=5000, comment="est-probe"
        )
        assert total == 1
        assert len(listener.commands) == 1
        assert listener.commands[0].get("maxTimeMS") == 5000
        assert listener.commands[0].get("comment") == "est-probe"


async def test_estimated_count_wraps_invalid_driver_option_in_query_error():
    async with init(Ticket):
        with pytest.raises(QueryError) as caught:
            await Ticket.estimated_count(unknown_driver_option=123)
        assert "unknown_driver_option" in str(caught.value)
        assert "estimated_count()" in str(caught.value)
        assert "unknown_driver_option" in caught.value.beanie_hint
        assert "remove it" in caught.value.beanie_hint
        assert caught.value.__cause__ is not None


async def test_estimated_count_on_uninitialized_model_raises():
    with pytest.raises(CollectionNotInitializedError) as caught:
        await UninitializedTicket.estimated_count()
    assert "UninitializedTicket" in str(caught.value)
    assert "not set up" in str(caught.value)
    assert "init_beanie" in caught.value.beanie_hint
