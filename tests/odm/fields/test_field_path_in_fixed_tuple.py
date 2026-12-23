"""docs/odm/find.md, "Fields are checked when you write them": the reference to a field inside a model that sits in a
tuple resolves like one inside a list. `Route.pair[0].zip_code` is
`pair.0.zip` for a fixed tuple, as it is `stops.0.zip` for a list and
`trail.0.zip` for a tuple of any length."""

import pytest
from pydantic import BaseModel, Field

from beanie import Document
from beanie.exceptions import UnknownFieldError
from tests.support.database import init

pytestmark = pytest.mark.feature


class Address(BaseModel):
    city: str
    zip_code: str = Field(alias="zip")


class Route(Document):
    pair: tuple[Address, int]
    trail: tuple[Address, ...] = ()
    stops: list[Address] = []


async def test_a_list_and_a_tuple_of_any_length_resolve_a_nested_field():
    async with init(Route):
        assert str(Route.stops[0].zip_code) == "stops.0.zip"
        assert str(Route.trail[0].zip_code) == "trail.0.zip"


@pytest.mark.xfail(
    strict=True,
    raises=pytest.fail.Exception,
    reason="the plan has no shape for a fixed tuple, so a model inside it has no fields; the plan must give a tuple a position for each member",
)
async def test_a_fixed_tuple_resolves_a_nested_field_by_position():
    async with init(Route):
        try:
            path = str(Route.pair[0].zip_code)
        except UnknownFieldError as error:
            pytest.fail(
                f"the path of a field in a fixed tuple is refused: {error}"
            )
        if path != "pair.0.zip":
            pytest.fail(f"the path is {path!r}, 'pair.0.zip' is expected")
        with pytest.raises(UnknownFieldError) as caught:
            Route.pair[0].nope
        if "did you mean" not in str(caught.value):
            pytest.fail(f"no suggestion in {str(caught.value)!r}")
