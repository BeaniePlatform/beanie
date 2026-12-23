"""A write that breaks a unique index is answered as a duplicate, by object and by query alike."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pymongo
import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie.platform.access._collection_rules import CollectionRules
from tests.support.database import init_on, scratch_database
from tests.support.mcp import LocalAssistant, assert_refused

pytestmark = pytest.mark.feature


class Member(Document):
    """A member with a unique email."""

    email: str
    name: str = ""

    class Settings:
        name = "mcp_dup_members"
        use_state_management = True
        indexes = [pymongo.IndexModel([("email", 1)], unique=True)]


GRANT = "mcp_dup_members:view,query,add,change,delete"
HOOKS = {"mcp_dup_members": CollectionRules(run_hooks=True)}


@pytest.fixture
async def members() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("mcp_dup") as db:
        await init_on(db, Member)
        await Member(email="a@x.io").insert()
        await Member(email="b@x.io").insert()
        yield db


async def test_inserting_a_duplicate_by_object_is_answered_as_a_duplicate(
    members: AsyncDatabase[Any],
) -> None:
    box = LocalAssistant(members, GRANT, models=[Member], collections=HOOKS)
    answer = await box.call(
        "change",
        {
            "way": "object",
            "step": "insert",
            "collection": "mcp_dup_members",
            "documents": [{"email": "a@x.io"}],
        },
    )
    assert_refused(answer, "DuplicateKey, code 11000")
    assert "a@x.io" not in str(answer)
    assert await members["mcp_dup_members"].count_documents({}) == 2


async def test_updating_into_a_duplicate_by_query_is_answered_as_a_duplicate(
    members: AsyncDatabase[Any],
) -> None:
    box = LocalAssistant(members, GRANT, models=[Member], collections=HOOKS)
    answer = await box.call(
        "change",
        {
            "way": "query",
            "step": "update",
            "collection": "mcp_dup_members",
            "filter": {"email": "b@x.io"},
            "update": {"$set": {"email": "a@x.io"}},
        },
    )
    assert_refused(answer, "DuplicateKey, code 11000")
    assert "a@x.io" not in str(answer)
    assert (
        await members["mcp_dup_members"].count_documents({"email": "b@x.io"})
        == 1
    )
