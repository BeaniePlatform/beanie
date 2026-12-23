"""`Annotated[T, Indexed(...)]` on a field makes an index at `init_beanie`
(docs/odm/indexes.md "Index on one field" and "Optional fields"): the kinds,
the arguments that go to MongoDB, the aliases, the types of the field, the
call form of Beanie 2 and the places where a mark is found."""

from enum import Enum
from typing import Annotated, Any

import pymongo
import pytest
from pydantic import Field, GetCoreSchemaHandler
from pydantic_core import CoreSchema, core_schema
from pymongo.errors import DuplicateKeyError

from beanie import Document
from beanie.fields import Indexed, PydanticObjectId
from tests.support.database import init
from tests.support.indexes import index_names, index_state

pytestmark = pytest.mark.feature


class Article(Document):
    slug: Annotated[str, Indexed(unique=True)]
    title: Annotated[str, Indexed()]
    nick: Annotated[str, Indexed(name="nick_idx", sparse=True)] = ""


class Gauge(Document):
    plain: Annotated[int, Indexed()] = 0
    down: Annotated[int, Indexed(index_type=pymongo.DESCENDING)] = 0
    body: Annotated[str, Indexed(index_type=pymongo.TEXT)] = ""


class Reading(Document):
    station: Annotated[str, Indexed(unique=True)] = Field(
        default="", alias="st"
    )
    level: Annotated[int, Indexed(sparse=True)] = Field(default=0, alias="lv")


class Contact(Document):
    email: Annotated[str, Indexed(unique=True)] | None = None
    nickname: Annotated[str, Indexed()] | None = None


class Tagged(Document):
    tags: list[Annotated[str, Indexed()]] = []
    labels: list[str] = []


class Hue:
    """A class that brings only its own pydantic schema."""

    def __init__(self, name: str) -> None:
        self.name = name

    @classmethod
    def __get_pydantic_core_schema__(
        cls, source: type[Any], handler: GetCoreSchemaHandler
    ) -> CoreSchema:
        return core_schema.no_info_plain_validator_function(
            lambda value: value if isinstance(value, cls) else cls(value)
        )


class Color(Enum):
    RED = "red"


class Paint(Document):
    owner: Annotated[PydanticObjectId, Indexed(unique=True)] | None = None
    color: Annotated[Color, Indexed()] = Color.RED
    shade: Annotated[Hue, Indexed(unique=True)] | None = None


async def test_a_mark_makes_an_ascending_index_and_the_arguments_go_to_the_server():
    async with init(Article):
        state = await index_state(Article.get_pymongo_collection())

    assert state == {
        "_id_": {"key": [("_id", 1)]},
        "slug_1": {"key": [("slug", 1)], "unique": True},
        "title_1": {"key": [("title", 1)]},
        "nick_idx": {"key": [("nick", 1)], "sparse": True},
    }


async def test_index_type_sets_the_kind_of_the_index():
    async with init(Gauge):
        state = await index_state(Gauge.get_pymongo_collection())

    assert state["plain_1"] == {"key": [("plain", 1)]}
    assert state["down_-1"] == {"key": [("down", -1)]}
    assert state["body_text"]["key"] == [("_fts", "text"), ("_ftsx", 1)]
    assert dict(state["body_text"]["weights"]) == {"body": 1}


async def test_an_alias_is_the_key_of_the_index_in_the_database():
    async with init(Reading):
        state = await index_state(Reading.get_pymongo_collection())
        await Reading(st="north").insert()
        with pytest.raises(DuplicateKeyError):
            await Reading(st="north").insert()

    assert state["st_1"] == {"key": [("st", 1)], "unique": True}
    assert state["lv_1"] == {"key": [("lv", 1)], "sparse": True}


async def test_a_mark_inside_an_optional_field_still_makes_its_index():
    async with init(Contact):
        state = await index_state(Contact.get_pymongo_collection())

    assert state["email_1"] == {"key": [("email", 1)], "unique": True}
    assert state["nickname_1"] == {"key": [("nickname", 1)]}


async def test_a_mark_on_the_items_of_a_list_makes_a_multikey_index():
    async with init(Tagged):
        names = await index_names(Tagged.get_pymongo_collection())
        await Tagged(tags=["a", "b"]).insert()
        found = await Tagged.find({"tags": "b"}).to_list()

    assert names == ["tags_1"]
    assert [item.tags for item in found] == [["a", "b"]]


async def test_a_mark_on_a_type_with_its_own_schema_makes_its_index():
    async with init(Paint):
        state = await index_state(Paint.get_pymongo_collection())
        saved = await Paint(owner=PydanticObjectId()).insert()
        read = await Paint.get(saved.id)

    assert state["owner_1"] == {"key": [("owner", 1)], "unique": True}
    assert state["color_1"] == {"key": [("color", 1)]}
    assert state["shade_1"] == {"key": [("shade", 1)], "unique": True}
    assert type(saved.owner) is PydanticObjectId
    assert read is not None
    assert read.color is Color.RED


async def test_the_call_form_of_beanie_two_makes_the_same_index():
    with pytest.warns(DeprecationWarning, match="Indexed"):

        class OldForm(Document):
            code: Indexed(str, unique=True)
            when: Indexed(str, "text", default_language="spanish")

    class NewForm(Document):
        code: Annotated[str, Indexed(unique=True)]
        when: Annotated[
            str, Indexed(index_type="text", default_language="spanish")
        ]

    async with init(OldForm, NewForm):
        old = await index_state(OldForm.get_pymongo_collection())
        new = await index_state(NewForm.get_pymongo_collection())

    assert old == new
    assert old["code_1"] == {"key": [("code", 1)], "unique": True}
    assert old["when_text"]["default_language"] == "spanish"


def test_the_result_of_the_call_form_still_builds_the_plain_value():
    with pytest.warns(DeprecationWarning, match="Indexed"):
        made = Indexed(int)

    assert type(made("7")) is int
    assert made("7") == 7


async def test_the_call_form_inside_a_list_makes_no_index_and_the_written_form_does():
    with pytest.warns(DeprecationWarning, match="Indexed"):

        class OldList(Document):
            tags: list[Indexed(str)] = []

    class WrittenList(Document):
        tags: list[Annotated[str, Indexed()]] = []

    async with init(OldList, WrittenList):
        old = await index_names(OldList.get_pymongo_collection())
        written = await index_names(WrittenList.get_pymongo_collection())

    assert old == []
    assert written == ["tags_1"]
