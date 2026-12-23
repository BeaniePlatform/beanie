"""The names `previous_changes()` reports after a save: dotted paths by
default, a whole top-level value with `state_management_replace_objects`."""

from typing import Any

import pytest

from beanie import Document
from tests.support.database import init

pytestmark = pytest.mark.feature


class Basket(Document):
    label: str
    data: dict[str, Any] = {}

    class Settings:
        use_state_management = True
        state_management_save_previous = True


class ReplacingBasket(Document):
    data: dict[str, Any] = {}

    class Settings:
        use_state_management = True
        state_management_save_previous = True
        state_management_replace_objects = True


@pytest.fixture
async def database():
    async with init(Basket, ReplacingBasket) as database:
        yield database


async def test_the_previous_changes_are_dotted_paths_by_default(database):
    basket = await Basket(label="one", data={"a": {"b": 1}, "c": 2}).insert()
    basket.data["a"]["b"] = 5
    await basket.save()
    assert basket.beanie_state.previous_changes() == {"data.a.b": 5}


async def test_the_previous_changes_follow_the_replace_objects_setting(
    database,
):
    basket = await ReplacingBasket(data={"a": {"b": 1}, "c": 2}).insert()
    basket.data["a"]["b"] = 5
    await basket.save()
    assert basket.beanie_state.previous_changes() == {
        "data": {"a": {"b": 5}, "c": 2}
    }
