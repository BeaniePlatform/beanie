"""`find_one(...).replace_one(doc)` builds a `ReplaceOne` query like
`update_one()` builds an `UpdateOne`: nothing is sent before the await, and the
awaited result is the write result (docs/odm/update.md, "Replace the first
match"). Every scenario checks the type and that nothing was sent BEFORE the
await, then the result after it."""

import pytest
from pymongo import monitoring
from pymongo.results import UpdateResult

import beanie.queries as queries
from beanie import Document
from beanie.bulk import BulkWriter
from beanie.exceptions import DocumentNotFoundError, QueryError
from tests.support.database import init
from tests.support.discard import discard

pytestmark = pytest.mark.feature


class Seen(monitoring.CommandListener):
    """The commands of the running test (a real driver listener)."""

    def __init__(self) -> None:
        self.database: str | None = None
        self.names: list[str] = []

    def started(self, event: monitoring.CommandStartedEvent) -> None:
        if event.database_name == self.database and event.command_name in {
            "update",
            "find",
            "aggregate",
            "insert",
        }:
            self.names.append(event.command_name)

    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        return None

    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        return None


seen = Seen()
monitoring.register(seen)


class Doc(Document):
    sku: str = ""
    qty: int = 0


class Versioned(Document):
    number: int = 0

    class Settings:
        use_revision = True


class Other(Document):
    name: str = ""


@pytest.fixture
async def database():
    async with init(Doc, Versioned, Other) as database:
        seen.database = database.name
        await Doc.insert_many([Doc(sku="a", qty=1), Doc(sku="b", qty=2)])
        seen.names.clear()
        yield database


def assert_lazy(query: object) -> None:
    assert isinstance(query, queries.ReplaceOne)
    assert seen.names == []


async def test_replace_one_builds_a_replace_one_and_sends_nothing(database):
    query = Doc.find_one(Doc.sku == "a").replace_one(Doc(sku="a", qty=9))
    assert_lazy(query)
    result = await query
    assert isinstance(result.raw, UpdateResult)
    assert result.modified_count == 1
    assert (await Doc.find_one(Doc.sku == "a")).qty == 9


async def test_a_query_that_is_never_awaited_changes_nothing(database):
    query = discard(
        Doc.find_one(Doc.sku == "a").replace_one(Doc(sku="a", qty=9))
    )
    assert_lazy(query)
    assert (await Doc.find_one(Doc.sku == "a")).qty == 1


async def test_a_bulk_writer_queues_the_replace_and_the_await_gives_none(
    database,
):
    async with BulkWriter() as writer:
        query = Doc.find_one(Doc.sku == "a").replace_one(
            Doc(sku="a", qty=5), bulk_writer=writer
        )
        assert_lazy(query)
        assert await query is None
        assert (await Doc.find_one(Doc.sku == "a")).qty == 1
    assert (await Doc.find_one(Doc.sku == "a")).qty == 5


def test_a_wrong_replacement_is_refused_at_the_call(
    database,
):
    with pytest.raises(QueryError) as caught:
        Doc.find_one(Doc.sku == "a").replace_one(Other())
    assert "Other" in str(caught.value)
    assert "Pass an instance of Doc" in (caught.value.beanie_hint or "")
    assert seen.names == []


async def test_a_driver_argument_that_a_replace_does_not_take_is_refused(
    database,
):
    query = Doc.find_one(Doc.sku == "a").replace_one(Doc(sku="a"), foo=1)
    assert_lazy(query)
    with pytest.raises(QueryError) as caught:
        await query
    assert "foo" in str(caught.value)


async def test_a_session_given_to_the_call_is_the_session_of_the_write(
    database,
):
    # the write is inside a transaction that is aborted: with the session the
    # row is not changed, without it the write would be committed outside
    async with (
        database.client.start_session() as session,
        await session.start_transaction(),
    ):
        query = Doc.find_one(Doc.sku == "a").replace_one(
            Doc(sku="a", qty=3), session=session
        )
        assert_lazy(query)
        await query
        await session.abort_transaction()
    assert (await Doc.find_one(Doc.sku == "a")).qty == 1


async def test_upsert_inserts_when_nothing_matches(database):
    query = Doc.find_one(Doc.sku == "zz").replace_one(
        Doc(sku="zz", qty=4), upsert=True
    )
    assert_lazy(query)
    result = await query
    assert result.upserted_id is not None
    assert (await Doc.find_one(Doc.sku == "zz")).qty == 4


async def test_a_replace_that_matches_nothing_is_a_not_found_error(database):
    query = Doc.find_one(Doc.sku == "none").replace_one(Doc(sku="none"))
    assert_lazy(query)
    with pytest.raises(DocumentNotFoundError):
        await query


async def test_a_model_with_a_revision_gets_a_new_revision_from_the_replace(
    database,
):
    stored = await Versioned(number=1).insert()
    old = stored.beanie_state.revision_id
    replacement = Versioned(number=2)
    seen.names.clear()
    query = Versioned.find_one(Versioned.id == stored.id).replace_one(
        replacement
    )
    assert_lazy(query)
    assert replacement.beanie_state.revision_id is None
    await query
    assert replacement.beanie_state.revision_id is not None
    assert replacement.beanie_state.revision_id != old
