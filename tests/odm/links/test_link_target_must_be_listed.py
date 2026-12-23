"""A class a link points to must be listed in the same `init_beanie` call: an
owner whose link or back link points to a class that is not listed is refused
at init with `LinkTargetNotListedError`, which names the class and the way
out."""

import pytest
from pydantic import Field

from beanie import Document
from beanie.exceptions import (
    BeanieError,
    InitError,
    LinkTargetNotListedError,
    ModelError,
)
from beanie.fields import BackLink, Link
from tests.support.database import init

pytestmark = pytest.mark.feature


class Lock(Document):
    key: str = ""


class Door(Document):
    lock: Link[Lock] | None = None


class Passenger(Document):
    seat: Link["Bus"] | None = None


class Bus(Document):
    passengers: list[BackLink[Passenger]] = Field(
        default_factory=list, json_schema_extra={"original_field": "seat"}
    )


async def test_an_owner_whose_link_target_is_not_listed_is_refused_at_init():
    with pytest.raises(LinkTargetNotListedError) as caught:
        async with init(Door):
            pass
    assert "Lock" in str(caught.value)
    assert (
        caught.value.beanie_hint
        == "Add Lock to document_models in init_beanie."
    )
    async with init(Door, Lock):
        pass


async def test_an_owner_with_a_back_link_to_a_class_not_listed_is_refused():
    with pytest.raises(LinkTargetNotListedError) as caught:
        async with init(Bus):
            pass
    assert "Passenger" in str(caught.value)
    async with init(Bus, Passenger):
        pass


async def test_the_error_is_an_init_error_a_model_error_and_a_beanie_error():
    with pytest.raises(LinkTargetNotListedError) as caught:
        async with init(Door):
            pass
    assert isinstance(caught.value, InitError)
    assert isinstance(caught.value, ModelError)
    assert isinstance(caught.value, BeanieError)
