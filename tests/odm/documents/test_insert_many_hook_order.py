"""The after actions of an owner run last: after the linked documents are
written, in `insert_many` and in a single `insert`."""

import pytest
from pydantic import Field

from beanie import Document
from beanie.actions import Insert, after_event
from beanie.fields import BackLink, Link, WriteRules
from tests.support.database import init

pytestmark = pytest.mark.feature

SEEN: list[tuple[str, int]] = []


class Cadet(Document):
    callsign: str
    squad: Link["Squad"] | None = None


class Squad(Document):
    motto: str
    cadets: list[BackLink[Cadet]] = Field(
        default_factory=list, json_schema_extra={"original_field": "squad"}
    )

    @after_event(Insert)
    async def count_cadets_written(self):
        written = await Cadet.get_pymongo_collection().count_documents(
            {"squad.$id": self.id}
        )
        SEEN.append((self.motto, written))


@pytest.fixture
async def database():
    async with init(Cadet, Squad) as database:
        SEEN.clear()
        yield database
    SEEN.clear()


def two_squads():
    first, second = Squad(motto="m1"), Squad(motto="m2")
    first.cadets = [
        Cadet(callsign="c1", squad=first),
        Cadet(callsign="c2", squad=first),
    ]
    second.cadets = [Cadet(callsign="c3", squad=second)]
    return first, second


async def test_insert_many_runs_the_after_hook_of_an_owner_last(database):
    first, second = two_squads()

    await Squad.insert_many([first, second], link_rule=WriteRules.WRITE)

    assert sorted(SEEN) == [("m1", 2), ("m2", 1)]


async def test_a_single_insert_runs_the_after_hook_of_the_owner_last(database):
    first, _ = two_squads()

    await first.insert(link_rule=WriteRules.WRITE)

    assert SEEN == [("m1", 2)]
