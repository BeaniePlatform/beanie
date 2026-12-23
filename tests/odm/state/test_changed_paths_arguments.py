"""`changed_paths` checks its arguments: a list of strings whose first
segment names a field of the model, by name or by alias."""

from typing import Any

import pytest
from pydantic import Field

from beanie import Document
from beanie.exceptions import BeanieError, UsageError
from tests.support.database import init

pytestmark = pytest.mark.unit


class Contact(Document):
    name: str
    nickname: str = Field(default="r", alias="storedNickname")

    class Settings:
        use_state_management = True


@pytest.fixture
async def database():
    async with init(Contact) as database:
        yield database


async def test_a_string_instead_of_a_list_is_an_error_with_a_hint(database):
    doc = await Contact(name="a").insert()
    text: Any = "name"
    with pytest.raises(UsageError, match="pass a list") as caught:
        doc.beanie_state.changed_paths(text)
    assert isinstance(caught.value, BeanieError)


async def test_an_unknown_first_segment_is_an_error_with_a_suggestion(
    database,
):
    doc = await Contact(name="a").insert()
    with pytest.raises(
        UsageError, match=r"has no field 'nmae'; did you mean 'name'\?\Z"
    ):
        doc.beanie_state.changed_paths(["nmae"])


async def test_an_item_that_is_not_a_string_is_a_beanie_error(database):
    doc = await Contact(name="a").insert()
    numbers: Any = [1]
    with pytest.raises(UsageError, match="must be strings"):
        doc.beanie_state.changed_paths(numbers)


async def test_a_path_through_the_alias_and_the_name_still_works(database):
    doc = await Contact(name="a").insert()
    doc.nickname = "changed"
    state = doc.beanie_state
    assert state.changed_paths(["storedNickname"]) == {"storedNickname"}
    assert state.changed_paths(["nickname"]) == {"nickname"}
