"""The key of `distinct`: it must be text, the first part is the name as
stored (the id and the Python name of an alias are refused), and a key the
server refuses is a driver error (docs/odm/aggregate.md, "Distinct values")."""

import pytest
from pydantic import ConfigDict, Field
from pymongo import monitoring

from beanie import Document, View
from beanie.exceptions import BeanieError, QueryError
from tests.support.database import init

pytestmark = pytest.mark.contract


class Source(Document):
    value: int = 0


class Loose(Document):
    model_config = ConfigDict(extra="allow")

    full: str = Field("", alias="fn")
    label: str | None = None


class Coded(Document):
    code: int = Field(0, alias="id")


class Narrow(View):
    value: int = 0

    class Settings:
        source = Source
        pipeline = [{"$match": {}}]


class Commands(monitoring.CommandListener):
    """The distinct and aggregate commands that go to the running test."""

    def __init__(self) -> None:
        self.database: str | None = None
        self.sent: list[str] = []

    def started(self, event: monitoring.CommandStartedEvent) -> None:
        if event.database_name == self.database and event.command_name in (
            "distinct",
            "aggregate",
        ):
            self.sent.append(event.command_name)

    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        pass

    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        pass


commands = Commands()
monitoring.register(commands)


@pytest.fixture
async def database():
    async with init(Source, Loose, Coded, Narrow) as database:
        commands.database = database.name
        commands.sent.clear()
        yield database


@pytest.fixture
async def rows(database):
    await Loose.get_pymongo_collection().insert_many(
        [{"label": "a"}, {"label": "A"}, {"fn": "stored"}]
    )
    commands.sent.clear()


# --------------------------------------------- a key that is not text


@pytest.mark.parametrize("links", [False, True])
@pytest.mark.parametrize("key", [5, None, ["a"], b"a", 1.5, {"a": 1}])
async def test_a_key_that_is_not_text_is_a_query_error(database, links, key):
    query = Loose.find(fetch_links=links)

    with pytest.raises(QueryError) as caught:
        await query.distinct(key)

    assert isinstance(caught.value, BeanieError)
    text = str(caught.value)
    assert "text" in text
    assert type(key).__name__ in text
    assert caught.value.beanie_hint


async def test_a_key_that_is_not_text_sends_nothing_to_the_server(database):
    for links in (False, True):
        with pytest.raises(QueryError):
            await Loose.find(fetch_links=links).distinct(5)

    assert commands.sent == []


# ------------------------------------- the key id and the name of an alias


@pytest.mark.parametrize("links", [False, True])
@pytest.mark.parametrize("key", ["id", "id.x", "full", "full.x"])
async def test_the_id_and_the_name_of_an_alias_are_a_query_error(
    database, links, key
):
    query = Loose.find(fetch_links=links)

    with pytest.raises(QueryError) as caught:
        await query.distinct(key)

    text = str(caught.value)
    assert key.split(".")[0] in text
    if key.startswith("id"):
        assert "_id" in text
    else:
        assert "fn" in text


async def test_the_id_error_sends_nothing_to_the_server(database):
    for links in (False, True):
        with pytest.raises(QueryError):
            await Loose.find(fetch_links=links).distinct("id")

    assert commands.sent == []


@pytest.mark.parametrize("links", [False, True])
async def test_a_name_no_field_has_is_an_empty_list(rows, links):
    assert await Loose.find(fetch_links=links).distinct("zzz") == []
    assert await Loose.find(fetch_links=links).distinct("zzz.id") == []


@pytest.mark.parametrize("links", [False, True])
async def test_a_field_stored_under_the_name_id_works(database, links):
    for code in (3, 1, 3):
        await Coded(code=code).insert()

    values = await Coded.find(fetch_links=links).distinct("id")

    assert sorted(values) == [1, 3]


async def test_an_undeclared_extra_field_called_id_is_refused(database):
    await Loose.get_pymongo_collection().insert_one({"id": "extra"})

    with pytest.raises(QueryError):
        await Loose.find().distinct("id")


async def test_a_view_without_an_id_field_refuses_id_too(database):
    await Source(value=4).insert()

    with pytest.raises(QueryError):
        await Narrow.find().distinct("id")
    assert await Narrow.find().distinct("value") == [4]
    assert len(await Narrow.find().distinct("_id")) == 1


# ---------------------------------------------- a key the server refuses


# Only keys that EVERY server version refuses on that path: MongoDB 8.0 also
# refused "", "$a", "a..b", "a.$b" and "$$ROOT", but 8.3 answers [] for them
# on the plain path, so a test with those keys depends on the server version.
@pytest.mark.parametrize(
    "links, key",
    [
        (False, "a\x00b"),
        (False, "\x00"),
        (False, "$a\x00b"),
        (True, "$a\x00b"),
    ],
)
async def test_a_key_the_server_refuses_is_a_driver_error(
    database, links, key
):
    with pytest.raises(BeanieError) as caught:
        await Loose.find(fetch_links=links).distinct(key)

    assert not isinstance(caught.value, QueryError)
