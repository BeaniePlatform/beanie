"""Paths through a Link to `dict[str, Model]` and through a union of models.
The valid paths work, a wrong name raises at the attribute."""

from typing import Any

import pytest
from pydantic import BaseModel

from beanie import Document
from beanie.exceptions import UnknownFieldError
from beanie.fields import Link
from tests.support.database import init

pytestmark = pytest.mark.unit


class Leaf(BaseModel):
    value: int = 0


class Alpha(BaseModel):
    a_only: int = 0
    shared: int = 0


class Beta(BaseModel):
    b_only: int = 0
    shared: int = 0


class Container(Document):
    by_key: dict[str, Leaf] = {}
    two_keys: dict[str, dict[str, Leaf]] = {}
    one: Alpha | Beta | None = None
    many: list[Alpha | Beta] = []
    free: Any = None


class Holder(Document):
    box: Link[Container]
    boxes: list[Link[Container]] = []


@pytest.fixture
async def database():
    async with init(Container, Holder) as database:
        yield database


def test_a_key_of_a_dict_of_models_through_a_link_is_a_valid_path(database):
    field = Holder.box.by_key["some_key"].value

    assert str(field) == "box.by_key.some_key.value"


def test_two_keys_through_a_link_are_a_valid_path(database):
    field = Holder.box.two_keys["k1"]["k2"].value

    assert str(field) == "box.two_keys.k1.k2.value"


def test_a_dict_of_models_through_a_link_in_a_list(database):
    assert str(Holder.boxes.by_key["k"].value) == "boxes.by_key.k.value"


def test_a_wrong_name_after_the_key_through_a_link_raises(database):
    with pytest.raises(UnknownFieldError) as caught:
        Holder.box.by_key["k"].valeu

    assert "no field 'valeu' in Leaf" in str(caught.value)


@pytest.mark.parametrize("name", ["a_only", "b_only", "shared"])
def test_every_member_of_a_union_is_a_known_place(database, name):
    assert str(getattr(Container.one, name)) == f"one.{name}"
    assert str(getattr(Container.many, name)) == f"many.{name}"
    assert str(getattr(Holder.box.one, name)) == f"box.one.{name}"


def test_a_name_in_no_member_of_a_union_raises(database):
    with pytest.raises(UnknownFieldError) as caught:
        Container.one.nowhere

    assert "nowhere" in str(caught.value)
