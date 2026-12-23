"""docs/odm/defining-a-document.md "Fields": Field() options work as in
Pydantic. A document field with `validation_alias=AliasChoices(...)` is read
from the first key the row has, in every read of the ODM, as
`model_validate` and a projection model read it."""

import pytest
from pydantic import AliasChoices, Field

from beanie import Document
from tests.support.database import init

pytestmark = pytest.mark.feature


class Person(Document):
    full_name: str = Field(alias="fullName")
    nick: str = Field("n", validation_alias=AliasChoices("nick", "nickname"))


@pytest.mark.xfail(
    strict=True,
    raises=pytest.fail.Exception,
    reason="a document reads only one key of an AliasChoices validation_alias: a row that holds the second choice gives the default and the next save overwrites it; the document must read every choice as a projection model does",
)
async def test_a_document_reads_the_second_choice_of_a_validation_alias():
    async with init(Person):
        inserted = await Person.get_pymongo_collection().insert_one(
            {"fullName": "A", "nickname": "zed"}
        )
        by_find_one = await Person.find_one()
        listed = await Person.find().to_list()
        by_get = await Person.get(inserted.inserted_id)
        with_links = await Person.find_one(fetch_links=True)

    nicks = {
        "find_one": by_find_one.nick if by_find_one else None,
        "to_list": listed[0].nick if listed else None,
        "get": by_get.nick if by_get else None,
        "find_one with fetch_links": with_links.nick if with_links else None,
    }
    wrong = {read: nick for read, nick in nicks.items() if nick != "zed"}
    if wrong:
        pytest.fail(f"the nick stored as 'nickname' is read as {wrong}")
