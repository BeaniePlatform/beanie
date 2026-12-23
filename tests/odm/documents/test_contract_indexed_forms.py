"""The forms of `Indexed`: `Annotated[str, Indexed()]` makes a plain index
named `<field>_1`, `Annotated[str, Indexed(unique=True)]` a unique one, and the
2.x call form `Indexed(str, unique=True)` gives the same index and warns."""

from typing import Annotated

import pytest

from beanie import Document
from beanie.fields import Indexed
from tests.support.database import init

pytestmark = pytest.mark.contract

CALL_FORM_WARNING = (
    "Indexed(type, ...) is deprecated, use Annotated[type, Indexed(...)]. "
    "It will be removed in a future release."
)


class Contact(Document):
    nick: Annotated[str, Indexed()]
    email: Annotated[str, Indexed(unique=True)]


async def indexes(model):
    return await model.get_pymongo_collection().index_information()


async def test_the_annotated_forms_make_a_plain_and_a_unique_index():
    async with init(Contact):
        found = await indexes(Contact)

    assert found["nick_1"]["key"] == [("nick", 1)]
    assert "unique" not in found["nick_1"]
    assert found["email_1"]["unique"] is True


async def test_the_call_form_gives_the_same_unique_index_and_warns_once():
    with pytest.warns(DeprecationWarning, match="Indexed\\(type") as recorded:

        class OldContact(Document):
            code: Indexed(str, unique=True)

    assert [str(item.message) for item in recorded] == [CALL_FORM_WARNING]
    async with init(OldContact):
        found = await indexes(OldContact)

    assert found["code_1"]["key"] == [("code", 1)]
    assert found["code_1"]["unique"] is True
