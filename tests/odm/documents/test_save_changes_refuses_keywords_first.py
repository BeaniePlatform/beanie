"""`save_changes()` takes no driver arguments: a keyword it does not know is
refused first, before validation and before any hook."""

import inspect

import pytest
from pydantic import Field

from beanie import Document
from beanie.actions import SaveChanges, before_event
from tests.support.database import init

pytestmark = pytest.mark.feature

CALLS: list[str] = []


class Ledger(Document):
    entries: int = Field(default=0)

    class Settings:
        validate_on_save = True
        use_state_management = True

    @before_event(SaveChanges)
    def remember_the_hook(self) -> None:
        CALLS.append("hook")


@pytest.fixture
async def stored():
    async with init(Ledger):
        CALLS.clear()
        ledger = await Ledger(entries=1).insert()
        CALLS.clear()
        yield ledger
    CALLS.clear()


def break_the_value(ledger: Ledger) -> None:
    """A value that validation would refuse: the refusal of `on_conflict`
    must come before it."""
    ledger.__dict__["entries"] = "not a number"


async def test_an_unknown_keyword_is_refused_before_validation_and_hooks(
    stored,
):
    break_the_value(stored)

    assert (
        "pymongo_kwargs"
        not in inspect.signature(Ledger.save_changes).parameters
    )
    with pytest.raises(
        TypeError, match="unexpected keyword argument"
    ) as caught:
        await stored.save_changes(comment="not taken")

    assert type(caught.value) is TypeError

    assert CALLS == []
