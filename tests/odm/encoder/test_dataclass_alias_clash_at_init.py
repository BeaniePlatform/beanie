"""Two fields of a dataclass stored under one name are refused by
`init_beanie` like those of a model: the same text with the names of the
fields (never the stored name) and the same hint, in a field of the Document,
nested in a model, inside a list and inside another dataclass."""

import dataclasses
from typing import Any

import pytest
from pydantic import BaseModel, Field
from pydantic.dataclasses import dataclass as pydantic_dataclass

from beanie import Document
from beanie.exceptions import ModelError
from tests.support.database import init

pytestmark = pytest.mark.contract

SECRET_NAME = "stored-name-4e1b"
HINT = "Give each field its own alias, or remove the alias of one."


@pydantic_dataclass
class ClashSpot:
    first: int = Field(1, alias=SECRET_NAME)
    second: int = Field(2, alias=SECRET_NAME)


@pydantic_dataclass
class ExcludedClashSpot:
    first: int = Field(1, alias=SECRET_NAME)
    second: int = Field(2, alias=SECRET_NAME, exclude=True)


@pydantic_dataclass
class NameSpot:
    name: str = "a"
    title: str = Field("b", alias="name")


@pydantic_dataclass
class OwnSpot:
    first: int = Field(1, alias="one")
    second: int = Field(2, alias="two")


@dataclasses.dataclass
class Plain:
    first: int = 1
    second: int = 2


@dataclasses.dataclass
class HoldsSpot:
    spot: ClashSpot


class SpotPart(BaseModel):
    spot: ClashSpot


class HoldsDataclass(Document):
    spot: ClashSpot


class HoldsExcludedDataclass(Document):
    spot: ExcludedClashSpot


class HoldsNameDataclass(Document):
    spot: NameSpot


class HoldsDataclassInList(Document):
    spots: list[ClashSpot] = []


class HoldsDataclassInModel(Document):
    part: SpotPart | None = None


class HoldsDataclassInDataclass(Document):
    holder: HoldsSpot


class HoldsFineDataclasses(Document):
    own: OwnSpot = OwnSpot()
    plain: Plain = Plain()


async def refused(*models: Any) -> ModelError:
    with pytest.raises(ModelError) as caught:
        async with init(*models):
            pass
    return caught.value


@pytest.mark.parametrize(
    "model",
    [HoldsDataclass, HoldsDataclassInList, HoldsDataclassInModel],
)
async def test_a_dataclass_with_two_fields_under_one_alias_is_refused(model):
    error = await refused(model)

    assert str(error) == (
        f"{model.__name__} holds ClashSpot: the fields 'first' and 'second' "
        "are stored under the same name"
    )
    assert error.beanie_hint == HINT
    assert error.beanie_code == "model"
    assert SECRET_NAME not in str(error)


async def test_a_dataclass_in_a_dataclass_is_checked_too():
    error = await refused(HoldsDataclassInDataclass)

    assert str(error) == (
        "HoldsDataclassInDataclass holds ClashSpot: the fields 'first' and "
        "'second' are stored under the same name"
    )


async def test_an_alias_equal_to_a_name_is_refused_in_a_dataclass():
    error = await refused(HoldsNameDataclass)

    assert str(error) == (
        "HoldsNameDataclass holds NameSpot: the fields 'name' and 'title' "
        "are stored under the same name"
    )
    assert error.beanie_hint == HINT


async def test_an_excluded_field_clash_in_a_dataclass_is_refused():
    error = await refused(HoldsExcludedDataclass)

    assert str(error) == (
        "HoldsExcludedDataclass holds ExcludedClashSpot: the fields 'first' "
        "and 'second' are stored under the same name"
    )
    assert error.beanie_hint == HINT
    assert error.beanie_code == "model"
    assert SECRET_NAME not in str(error)


async def test_dataclasses_with_their_own_names_are_fine():
    async with init(HoldsFineDataclasses):
        await HoldsFineDataclasses().insert()
        assert await HoldsFineDataclasses.find_all().count() == 1
