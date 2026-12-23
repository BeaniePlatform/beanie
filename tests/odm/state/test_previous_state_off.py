"""A class that keeps state but not the previous state refuses the previous
questions with its own error, a kind of the state-off error; a class with state
off keeps the plain state-off error."""

import pytest

from beanie import Document
from beanie.exceptions import (
    BeanieError,
    StateManagementOffError,
    StatePreviousOffError,
)
from tests.support.database import init

pytestmark = pytest.mark.unit


class Ledger(Document):
    owner: str = "ann"

    class Settings:
        use_state_management = True


class UntrackedLedger(Document):
    owner: str = "ann"


@pytest.fixture
async def database():
    async with init(Ledger, UntrackedLedger) as database:
        yield database


def test_the_save_previous_error_is_a_kind_of_state_off_error():
    assert issubclass(StatePreviousOffError, StateManagementOffError)
    assert issubclass(StatePreviousOffError, BeanieError)
    assert issubclass(StatePreviousOffError, RuntimeError)


@pytest.mark.parametrize(
    "ask",
    [
        lambda state: state.previous_changes(),
        lambda state: state.has_changed,
    ],
    ids=["previous_changes", "has_changed"],
)
async def test_save_previous_off_is_named_when_the_previous_is_asked(
    database, ask
):
    ledger = await Ledger().insert()
    with pytest.raises(StatePreviousOffError) as raised:
        ask(ledger.beanie_state)
    assert type(raised.value) is StatePreviousOffError
    assert str(raised.value) == (
        "This document's state management has save_previous turned off, "
        "so there is no previous snapshot to compare against"
    )
    assert raised.value.beanie_hint == (
        "Set state_management_save_previous = True in the Settings of the "
        "class."
    )
    assert raised.value.collection == Ledger.get_pymongo_collection().name
    assert raised.value.document_id == ledger.id


async def test_the_base_error_catches_it(database):
    ledger = await Ledger().insert()
    with pytest.raises(StateManagementOffError):
        ledger.beanie_state.previous_changes()


async def test_the_previous_saved_state_stays_none_without_save_previous(
    database,
):
    ledger = await Ledger().insert()
    assert ledger.beanie_state.previous_saved_state is None


async def test_state_off_wins_over_save_previous_off(database):
    ledger = await UntrackedLedger().insert()
    with pytest.raises(StateManagementOffError) as raised:
        ledger.beanie_state.previous_changes()
    assert type(raised.value) is StateManagementOffError
    assert str(raised.value) == (
        "State management is turned off for this document"
    )
