"""`save()` takes the driver arguments of the replace it makes: a name that
call does not take is refused first, before validation and any hook."""

import pytest
from pydantic import Field

from beanie import Document
from beanie.actions import Save, before_event
from beanie.bulk import BulkWriter
from beanie.exceptions import QueryError
from tests.support.database import init

pytestmark = pytest.mark.feature

CALLS: list[str] = []


class Ledger(Document):
    entries: int = Field(default=0)

    class Settings:
        validate_on_save = True

    @before_event(Save)
    def remember_the_hook(self) -> None:
        CALLS.append("hook")


@pytest.fixture
async def stored():
    async with init(Ledger):
        ledger = await Ledger(entries=1).insert()
        CALLS.clear()
        yield ledger
    CALLS.clear()


async def test_an_unknown_keyword_is_refused_before_validation_and_hooks(
    stored,
):
    stored.__dict__["entries"] = "not a number"

    with pytest.raises(QueryError, match="'foo'"):
        await stored.save(foo=1)

    assert CALLS == []


async def test_a_name_the_driver_takes_still_passes(stored):
    await stored.save(comment="a save")

    assert CALLS == ["hook"]


@pytest.mark.parametrize(
    "name, value",
    [
        ("comment", "x"),
        ("let", {"a": 1}),
        ("bypass_document_validation", True),
    ],
)
async def test_a_queued_save_refuses_what_the_queue_does_not_take_first(
    stored, name, value
):
    stored.__dict__["entries"] = "not a number"

    async with BulkWriter() as writer:
        with pytest.raises(QueryError, match=name):
            await stored.save(bulk_writer=writer, **{name: value})

    assert CALLS == []


@pytest.mark.parametrize("name", ["upsert", "filter", "replacement"])
async def test_a_name_that_beanie_sets_is_refused_and_says_so(stored, name):
    with pytest.raises(QueryError, match="set by Beanie itself") as caught:
        await stored.save(**{name: 1})

    assert repr(name) in str(caught.value)
    assert CALLS == []
