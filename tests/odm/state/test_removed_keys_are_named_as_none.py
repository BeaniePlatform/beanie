"""A key that is gone is named with `None`, one rule for both values of
`keep_nulls`: a key removed from a dict field is `data.key: None`, an emptied
dict is one name for each removed key, a deleted extra field is `{name: None}`
and not the whole document. With `state_management_replace_objects` the
object stays whole. The write is the same as before."""

from typing import Any

import pytest
from pydantic import BaseModel, ConfigDict

from beanie import Document
from beanie.documents import MergeStrategy
from tests.support.database import init

pytestmark = pytest.mark.feature


class Basket(Document):
    label: str = "one"
    data: dict[str, Any] = {}

    class Settings:
        use_state_management = True
        state_management_save_previous = True


class BasketWithoutNulls(Document):
    label: str = "one"
    data: dict[str, Any] = {}

    class Settings:
        use_state_management = True
        state_management_save_previous = True
        keep_nulls = False


class BasketKeepingObjects(Document):
    label: str = "one"
    data: dict[str, Any] = {}

    class Settings:
        use_state_management = True
        state_management_replace_objects = True


class OpenBasket(Document):
    model_config = ConfigDict(extra="allow")
    quantity: int = 0

    class Settings:
        use_state_management = True
        state_management_save_previous = True


class OpenBasketWithoutNulls(Document):
    model_config = ConfigDict(extra="allow")
    quantity: int = 0

    class Settings:
        use_state_management = True
        keep_nulls = False


class Dimensions(BaseModel):
    width: int = 1
    height: int = 2
    marks: list[int] = [1]


class Parcel(Document):
    size: Dimensions = Dimensions()

    class Settings:
        use_state_management = True


class ParcelWithoutNulls(Document):
    size: Dimensions = Dimensions()

    class Settings:
        use_state_management = True
        keep_nulls = False


@pytest.fixture
async def database():
    async with init(
        Basket,
        BasketWithoutNulls,
        BasketKeepingObjects,
        OpenBasket,
        OpenBasketWithoutNulls,
        Parcel,
        ParcelWithoutNulls,
    ) as database:
        yield database


async def stored_row(document):
    row = (
        await type(document)
        .get_pymongo_collection()
        .find_one({"_id": document.id})
    )
    assert row is not None
    return row


BASKETS = [Basket, BasketWithoutNulls]


@pytest.mark.parametrize("model", BASKETS)
async def test_a_removed_dict_key_is_named_as_none(database, model):
    basket = await model(data={"a": 1, "b": 2}).insert()
    del basket.data["b"]

    assert basket.beanie_state.changes() == {"data.b": None}


@pytest.mark.parametrize("model", BASKETS)
async def test_an_emptied_dict_names_every_removed_key(database, model):
    basket = await model(data={"a": 1, "b": 2}).insert()
    basket.data = {}

    assert basket.beanie_state.changes() == {"data.a": None, "data.b": None}


@pytest.mark.parametrize("model", BASKETS)
async def test_a_removed_key_of_a_deeper_dict_is_named_by_its_path(
    database, model
):
    basket = await model(data={"outer": {"mid": {"a": 1, "b": 2}}}).insert()
    del basket.data["outer"]["mid"]["b"]

    assert basket.beanie_state.changes() == {"data.outer.mid.b": None}


@pytest.mark.parametrize("model", BASKETS)
async def test_the_names_with_none_come_after_the_other_changes(
    database, model
):
    basket = await model(data={"a": 1, "b": 2}).insert()
    del basket.data["b"]
    basket.label = "two"
    basket.data["a"] = 5

    changes = basket.beanie_state.changes()

    assert changes == {"label": "two", "data.a": 5, "data.b": None}
    assert list(changes)[-1] == "data.b"


@pytest.mark.parametrize("model", BASKETS)
async def test_the_previous_changes_name_the_removed_key_too(database, model):
    basket = await model(data={"a": 1, "b": 2}).insert()
    del basket.data["b"]
    await basket.save_changes()

    assert basket.beanie_state.previous_changes() == {"data.b": None}


@pytest.mark.parametrize("model", BASKETS)
async def test_the_write_of_a_removed_key_stores_the_new_dict(database, model):
    basket = await model(data={"a": 1, "b": 2}).insert()
    del basket.data["b"]
    await basket.save_changes()

    assert (await stored_row(basket))["data"] == {"a": 1}
    assert basket.beanie_state.is_changed is False


@pytest.mark.parametrize("model", [Parcel, ParcelWithoutNulls])
async def test_a_dict_assigned_to_a_nested_model_names_its_missing_keys(
    database, model
):
    parcel = await model().insert()
    parcel.size = {"width": 10, "height": 20}

    assert parcel.beanie_state.changes() == {
        "size.width": 10,
        "size.height": 20,
        "size.marks": None,
    }


async def test_replace_objects_keeps_the_whole_object(database):
    basket = await BasketKeepingObjects(data={"a": 1, "b": 2}).insert()
    del basket.data["b"]

    assert basket.beanie_state.changes() == {"data": {"a": 1}}


@pytest.mark.parametrize("model", [OpenBasket, OpenBasketWithoutNulls])
async def test_a_deleted_extra_field_is_named_as_none(database, model):
    basket = await model(quantity=1, foo=1, bar=2).insert()
    del basket.foo

    assert basket.beanie_state.changes() == {"foo": None}
    assert basket.beanie_state.has_pending_write is True


@pytest.mark.parametrize("model", [OpenBasket, OpenBasketWithoutNulls])
async def test_a_deleted_extra_field_and_an_edit_are_both_named(
    database, model
):
    basket = await model(quantity=1, foo=1, bar=2).insert()
    del basket.foo
    basket.quantity = 5

    assert basket.beanie_state.changes() == {"quantity": 5, "foo": None}


async def test_a_deleted_extra_field_is_still_unset_in_the_row(database):
    basket = await OpenBasket(quantity=1, foo=1, bar=2).insert()
    del basket.foo
    await basket.save_changes()

    row = await stored_row(basket)
    assert "foo" not in row
    assert (row["quantity"], row["bar"]) == (1, 2)


async def test_the_previous_changes_name_a_deleted_extra_field_as_none(
    database,
):
    basket = await OpenBasket(quantity=1, foo=1, bar=2).insert()
    del basket.foo
    await basket.save_changes()

    assert basket.beanie_state.previous_changes() == {"foo": None}


async def test_a_removed_key_stays_removed_after_a_local_refresh(database):
    remote = await Basket(data={"a": 1, "b": 2}).insert()
    local = await Basket.get(remote.id)
    del local.data["b"]
    remote.data["c"] = 3
    await remote.save()

    await local.refresh(merge_strategy=MergeStrategy.LOCAL)

    assert local.data == {"a": 1}


async def test_a_key_with_a_dot_stays_removed_after_a_local_refresh(database):
    remote = await Basket(data={"x.y": 1, "b": 2}).insert()
    local = await Basket.get(remote.id)
    del local.data["x.y"]
    remote.data["c"] = 3
    await remote.save()

    assert local.beanie_state.changes() == {"data.x.y": None}

    await local.refresh(merge_strategy=MergeStrategy.LOCAL)

    assert local.data == {"b": 2}
