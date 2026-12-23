"""`on_conflict` is gone: `save()`, `save_changes()` and `update()` refuse it
first, before validation, before any hook and before anything is sent."""

import pytest
from pydantic import Field

from beanie import Document
from beanie.actions import Replace, Save, Update, before_event
from beanie.exceptions import UsageError
from tests.support.database import init

pytestmark = pytest.mark.feature

CALLS: list[str] = []


class Ledger(Document):
    entries: int = Field(default=0)

    class Settings:
        validate_on_save = True
        use_state_management = True

    @before_event(Save, Replace, Update)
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


async def test_save_refuses_on_conflict_before_validation_and_hooks(stored):
    break_the_value(stored)

    with pytest.raises(UsageError, match=r"not an option of save\(\)"):
        await stored.save(on_conflict="RAISE")

    assert CALLS == []


async def test_save_changes_refuses_on_conflict_before_validation_and_hooks(
    stored,
):
    break_the_value(stored)

    with pytest.raises(
        TypeError, match="unexpected keyword argument"
    ) as caught:
        await stored.save_changes(on_conflict="RAISE")

    assert type(caught.value) is TypeError
    assert CALLS == []


async def test_replace_refuses_on_conflict_before_validation_and_hooks(stored):
    break_the_value(stored)

    with pytest.raises(
        UsageError, match=r"not an option of replace\(\)"
    ) as caught:
        await stored.replace(on_conflict="RAISE")

    assert "Remove on_conflict from the call." in caught.value.beanie_hint
    assert CALLS == []


async def test_update_refuses_on_conflict_before_hooks(stored):
    with pytest.raises(UsageError, match=r"of update\(\), set\(\) or inc\(\)"):
        await stored.update({"$set": {"entries": 2}}, on_conflict="RAISE")

    assert CALLS == []
    assert (await Ledger.get(stored.id)).entries == 1
