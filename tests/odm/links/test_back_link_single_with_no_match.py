"""A single back link with no document pointing back. Optional: `None` after
the load. Required: the placeholder `BackLink` stays, and `save()` does not
write it.

The test of the optional field is a pin of the result (the default is None
too, so no change of the lookup alone turns it red; a change that gives the
field a placeholder does). `fetch_link()` with no match does not touch the
field, so only the required field is asserted there."""

import pytest
from pydantic import Field

from beanie import Document
from beanie.fields import BackLink, Link
from tests.support.database import init

pytestmark = pytest.mark.contract


class Account(Document):
    name: str
    optional: BackLink["Login"] | None = Field(
        None, json_schema_extra={"original_field": "account"}
    )
    required: BackLink["Login"] = Field(
        json_schema_extra={"original_field": "account"}
    )


class Login(Document):
    account: Link[Account] | None = None


@pytest.fixture
async def database():
    async with init(Account, Login) as database:
        yield database


async def test_an_optional_single_back_link_with_no_match_is_none(database):
    await Account.model_validate({"name": "t", "required": None}).insert()
    found = await Account.find_one(fetch_links=True)
    assert found.optional is None


async def test_a_required_single_back_link_with_no_match_keeps_the_placeholder(
    database,
):
    await Account.model_validate({"name": "t", "required": None}).insert()
    found = await Account.find_one(fetch_links=True)
    assert isinstance(found.required, BackLink)


async def test_save_does_not_write_the_placeholder(database):
    await Account.model_validate({"name": "t", "required": None}).insert()
    found = await Account.find_one(fetch_links=True)
    found.name = "u"
    await found.save()
    row = await Account.get_pymongo_collection().find_one({})
    assert row["name"] == "u"
    assert "required" not in row
    assert "optional" not in row


async def test_a_match_fills_both(database):
    account = await Account.model_validate(
        {"name": "t", "required": None}
    ).insert()
    await Login(account=account).insert()
    found = await Account.find_one(fetch_links=True)
    assert isinstance(found.optional, Login)
    assert isinstance(found.required, Login)


async def test_fetch_link_with_no_match_leaves_the_placeholder_of_a_required(
    database,
):
    account = await Account.model_validate(
        {"name": "t", "required": None}
    ).insert()
    await account.fetch_link("required")
    assert isinstance(account.required, BackLink)
