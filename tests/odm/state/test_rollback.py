"""`beanie_state.rollback()` puts the saved values back into the document,
frozen fields included, and does not count as a change."""

from typing import Any

import pytest
from pydantic import Field

from beanie import Document
from tests.support.database import init

pytestmark = pytest.mark.feature


class Basket(Document):
    label: str
    data: dict[str, Any] = {}
    tags: list[Any] = []

    class Settings:
        use_state_management = True


class Sealed(Document):
    label: str
    serial: int = Field(default=1, frozen=True)

    class Settings:
        use_state_management = True


@pytest.fixture
async def database():
    async with init(Basket, Sealed) as database:
        yield database


@pytest.fixture
async def basket(database):
    return await Basket(
        label="one", data={"a": {"b": 1}, "c": 2}, tags=[3, 1, 2]
    ).insert()


def test_rollback_restores_a_scalar_to_the_saved_value(basket):
    basket.label = "333"
    basket.beanie_state.rollback()

    assert basket.label == "one"


def test_rollback_restores_the_saved_values_and_is_quiet_after(basket):
    basket.label = "changed"
    basket.data["a"]["b"] = 42
    basket.tags.append(7)
    basket.beanie_state.rollback()
    assert (basket.label, basket.data, basket.tags) == (
        "one",
        {"a": {"b": 1}, "c": 2},
        [3, 1, 2],
    )
    assert basket.beanie_state.is_changed is False
    assert basket.beanie_state.changes() == {}


def test_rollback_of_an_unchanged_document_changes_nothing(basket):
    before = basket.model_dump()
    basket.beanie_state.rollback()
    assert basket.model_dump() == before


async def test_rollback_writes_into_frozen_fields_too(database):
    sealed = await Sealed(label="one").insert()
    sealed.__dict__["serial"] = 5  # a frozen field cannot be assigned
    assert sealed.beanie_state.is_changed is True
    sealed.beanie_state.rollback()
    assert sealed.serial == 1
    assert sealed.beanie_state.is_changed is False


def test_rollback_does_not_count_its_own_restore_as_a_change(basket):
    basket.label = "changed"
    basket.beanie_state.rollback()
    assert basket.beanie_state.is_changed is False
    assert basket.beanie_state.saved_state["label"] == "one"
