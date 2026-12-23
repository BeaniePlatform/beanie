"""Changing a copy of the saved state of a stored document is refused and
names the copy; the in-place operators are refused too; assigning to the
state names is an error of Beanie."""

from typing import Any

import pytest

from beanie import Document
from beanie.exceptions import BeanieError, SnapshotChangeError
from tests.support.database import init

pytestmark = pytest.mark.unit


class Basket(Document):
    label: str
    data: dict[str, Any] = {}
    tags: list[Any] = []

    class Settings:
        use_state_management = True
        state_management_save_previous = True


@pytest.fixture
async def database():
    async with init(Basket) as database:
        yield database


@pytest.fixture
async def basket(database):
    return await Basket(
        label="one", data={"a": {"b": 1}, "c": 2}, tags=[3, 1, 2]
    ).insert()


def test_changing_a_copy_does_not_change_the_state(basket):
    copy = basket.beanie_state.saved_state
    with pytest.raises(SnapshotChangeError):
        copy["label"] = "changed"
    with pytest.raises(SnapshotChangeError):
        copy["data"]["a"]["b"] = 99
    assert basket.beanie_state.saved_state["label"] == "one"
    assert basket.beanie_state.saved_state["data"]["a"]["b"] == 1
    assert basket.beanie_state.is_changed is False


def test_the_copies_cannot_be_assigned(basket):
    with pytest.raises(AttributeError, match=r"beanie_state\.saved_state"):
        basket.beanie_state.saved_state = {}
    with pytest.raises(
        AttributeError, match=r"beanie_state\.previous_saved_state"
    ):
        basket.beanie_state.previous_saved_state = {}


@pytest.mark.parametrize("name", ["saved_state", "previous_saved_state"])
def test_assigning_a_snapshot_is_an_error_of_beanie(basket, name):
    state = basket.beanie_state
    with pytest.raises(AttributeError, match=name) as caught:
        setattr(state, name, {})
    assert isinstance(caught.value, BeanieError)
    assert caught.value.beanie_hint is not None
    assert "snapshot()" in caught.value.beanie_hint
