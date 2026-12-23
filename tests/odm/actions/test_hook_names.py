"""What the name of a function decides about a hook: a marked function whose
name starts with two underscores in a class body is name-mangled by Python to
`_Class__name`, so it is an ordinary hook and runs. Only a name that starts
and ends with two underscores (`__name__`) is not a hook, even when marked."""

import pytest

from beanie import Document
from beanie.actions import Insert, after_event, before_event
from tests.support.database import init

pytestmark = pytest.mark.feature

LOG: list[str] = []


class Entry(Document):
    n: int = 0

    @before_event(Insert)
    def __private_stamp(self):
        LOG.append("mangled before")

    @after_event(Insert)
    def __dunder_note__(self):
        LOG.append("dunder after")

    @after_event(Insert)
    def plain_note(self):
        LOG.append("plain after")


@pytest.fixture
async def ready():
    async with init(Entry):
        LOG.clear()
        yield


async def test_a_hook_with_two_leading_underscores_is_mangled_and_runs(ready):
    await Entry(n=1).insert()
    assert LOG == ["mangled before", "plain after"]


async def test_a_marked_name_that_starts_and_ends_with_two_underscores_is_no_hook(
    ready,
):
    await Entry(n=1).insert()
    assert "dunder after" not in LOG


async def test_the_mangled_hook_is_skipped_by_the_name_of_its_function(ready):
    await Entry(n=1).insert(skip_actions=["__private_stamp"])
    assert LOG == ["plain after"]
