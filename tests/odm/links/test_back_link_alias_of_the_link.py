"""A back link finds the documents that point at it also when the forward
`Link` on the other class has an `alias` (the row stores the alias)."""

import pytest
from pydantic import ConfigDict, Field

from beanie import Document
from beanie.fields import BackLink, Link
from tests.support.database import init

pytestmark = pytest.mark.feature


class Group(Document):
    name: str
    members: list[BackLink["Member"]] = Field(
        default_factory=list, json_schema_extra={"original_field": "group"}
    )
    first: BackLink["Member"] | None = Field(
        None, json_schema_extra={"original_field": "group"}
    )


class Member(Document):
    model_config = ConfigDict(populate_by_name=True)

    title: str = "s"
    group: Link[Group] | None = Field(None, alias="grp")


@pytest.fixture
async def group():
    async with init(Group, Member):
        group = await Group(name="t").insert()
        await Member(title="a", group=group).insert()
        yield group


async def test_the_stored_row_uses_the_alias(group):
    row = await Member.get_pymongo_collection().find_one({})
    assert "grp" in row
    assert "group" not in row


async def test_a_list_of_back_links_is_filled_by_find(group):
    found = await Group.find_one(fetch_links=True)
    assert [item.title for item in found.members] == ["a"]


async def test_a_single_back_link_is_filled_by_find(group):
    found = await Group.find_one(fetch_links=True)
    assert found.first is not None
    assert found.first.title == "a"


async def test_fetch_link_fills_the_back_links(group):
    await group.fetch_link("members")
    assert [item.title for item in group.members] == ["a"]
    await group.fetch_link("first")
    assert group.first is not None
    assert group.first.title == "a"
