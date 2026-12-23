"""The options of `distinct`: the options of the call win over the ones of the
query, and a key that the server refuses is sent as a `distinct` command even
on a query that follows links (docs/odm/query-options.md, "Which value wins";
docs/odm/aggregate.md, "Distinct values"). A real command listener of the
driver sees the commands."""

import pytest
from pymongo import monitoring

from beanie import Document
from beanie.exceptions import ExternalError
from beanie.fields import Link
from tests.support.database import init

pytestmark = pytest.mark.feature


class Owner(Document):
    name: str = ""


class Pet(Document):
    name: str = ""
    owner: Link[Owner] | None = None


class Commands(monitoring.CommandListener):
    """The distinct and aggregate commands of the database of the test."""

    def __init__(self) -> None:
        self.database: str | None = None
        self.sent: list[dict] = []

    def started(self, event: monitoring.CommandStartedEvent) -> None:
        if event.database_name == self.database and event.command_name in (
            "distinct",
            "aggregate",
        ):
            self.sent.append(
                {"name": event.command_name, "command": dict(event.command)}
            )

    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        pass

    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        pass


commands = Commands()
monitoring.register(commands)


@pytest.fixture
async def pets():
    async with init(Owner, Pet) as database:
        owner = await Owner(name="Ada").insert()
        await Pet(name="Rex", owner=owner).insert()
        commands.database = database.name
        commands.sent.clear()
        yield


async def test_the_time_limit_of_the_call_wins_over_the_one_of_the_query(pets):
    query = Pet.find(max_time_ms=60_000)

    assert await query.distinct("name", max_time_ms=30_000) == ["Rex"]
    assert await query.distinct("name") == ["Rex"]

    called, kept = commands.sent
    assert called["command"]["maxTimeMS"] == 30_000
    assert kept["command"]["maxTimeMS"] == 60_000


async def test_a_refused_key_on_a_links_query_is_a_distinct_command(pets):
    with pytest.raises(ExternalError):
        await Pet.find(fetch_links=True).distinct("owner.$name")

    assert [sent["name"] for sent in commands.sent] == ["distinct"]
