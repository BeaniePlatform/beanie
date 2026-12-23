"""Two fields stored under one name are refused by `init_beanie`, with the
names of the fields (never the stored name) and a hint, not at the first
write. The check also looks into the models a Document holds."""

from typing import Any

import pytest
from pydantic import BaseModel, Field

from beanie import Document
from beanie.exceptions import ModelError
from tests.support.database import init

pytestmark = pytest.mark.contract

SECRET_NAME = "stored-name-4e1b"
HINT = "Give each field its own alias, or remove the alias of one."


class TwoAliases(Document):
    first: str = Field("a", alias=SECRET_NAME)
    second: str = Field("b", alias=SECRET_NAME)


class AliasIsAName(Document):
    name: str = "a"
    title: str = Field("b", alias="name")


class AliasPart(BaseModel):
    first: int = Field(1, alias=SECRET_NAME)
    second: int = Field(2, alias=SECRET_NAME)


class NamePart(BaseModel):
    name: str = "a"
    title: str = Field("b", alias="name")


class HoldsNameClash(Document):
    part: NamePart | None = None


class HoldsClash(Document):
    part: AliasPart | None = None


class HoldsClashInList(Document):
    parts: list[AliasPart] = []


class ExcludedTwin(Document):
    first: str = Field("a", alias="shared")
    second: str = Field("b", alias="shared", exclude=True)


class BothExcludedTwins(Document):
    first: str = Field("a", alias="shared", exclude=True)
    second: str = Field("b", alias="shared", exclude=True)


class ExcludedAliasPart(BaseModel):
    first: int = Field(1, alias=SECRET_NAME)
    second: int = Field(2, alias=SECRET_NAME, exclude=True)


class HoldsExcludedClash(Document):
    part: ExcludedAliasPart | None = None


class OwnAliases(Document):
    first: str = Field("a", alias="one")
    second: str = Field("b", alias="two")


async def refused(*models: Any) -> ModelError:
    with pytest.raises(ModelError) as caught:
        async with init(*models):
            pass
    return caught.value


async def test_two_fields_with_one_alias_are_refused_at_init():
    error = await refused(TwoAliases)

    assert str(error) == (
        "TwoAliases: the fields 'first' and 'second' are stored under the "
        "same name"
    )
    assert error.beanie_hint == HINT
    assert error.beanie_code == "model"
    assert SECRET_NAME not in str(error)


async def test_an_alias_equal_to_the_name_of_another_field_is_refused():
    error = await refused(AliasIsAName)

    assert str(error) == (
        "AliasIsAName: the fields 'name' and 'title' are stored under the "
        "same name"
    )
    assert error.beanie_hint == HINT


async def test_an_alias_equal_to_a_name_is_refused_in_a_held_model_too():
    error = await refused(HoldsNameClash)

    assert str(error) == (
        "HoldsNameClash holds NamePart: the fields 'name' and 'title' are "
        "stored under the same name"
    )


@pytest.mark.parametrize("model", [HoldsClash, HoldsClashInList])
async def test_a_model_held_by_the_document_is_checked_too(model):
    error = await refused(model)

    assert str(error) == (
        f"{model.__name__} holds AliasPart: the fields 'first' and 'second' "
        "are stored under the same name"
    )
    assert SECRET_NAME not in str(error)


async def test_a_field_with_exclude_true_clashes_like_any_other():
    error = await refused(ExcludedTwin)

    assert str(error) == (
        "ExcludedTwin: the fields 'first' and 'second' are stored under the "
        "same name"
    )
    assert error.beanie_hint == HINT


async def test_two_excluded_fields_with_one_alias_are_refused():
    error = await refused(BothExcludedTwins)

    assert str(error) == (
        "BothExcludedTwins: the fields 'first' and 'second' are stored under "
        "the same name"
    )
    assert error.beanie_hint == HINT


async def test_an_excluded_field_clash_in_a_held_model_is_refused():
    error = await refused(HoldsExcludedClash)

    assert str(error) == (
        "HoldsExcludedClash holds ExcludedAliasPart: the fields 'first' and "
        "'second' are stored under the same name"
    )
    assert error.beanie_hint == HINT
    assert SECRET_NAME not in str(error)


async def test_fields_with_their_own_aliases_are_fine():
    async with init(OwnAliases):
        await OwnAliases().insert()
        assert await OwnAliases.find_all().count() == 1
