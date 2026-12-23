"""Every write step (insert, change, delete, restore) needs the view of the
collection it writes to, and the `change` tool is not offered to a client that
holds no write with the view."""

from __future__ import annotations

from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie._odm.privileges import Privileges
from beanie._rights import Right
from beanie._rights_patterns import Name
from beanie.platform.access import AccessRole, Collections, Principal, RunMode
from beanie.platform.access._audit import MemoryAudit
from beanie.platform.access._role import effective
from beanie.platform.explore._store import QueryStore
from beanie.platform.mcp import McpConfig
from beanie.platform.mcp._runtime import Session
from beanie.platform.mcp._toolbox import Toolbox
from tests.support.database import init_on, scratch_database
from tests.support.mcp import LocalAssistant, assert_refused

pytestmark = pytest.mark.scenario

pytest.importorskip("mcp")


class Mug(Document):
    colour: str

    class Settings:
        name = "wv_mugs"
        use_soft_delete = True


def _role(name: str, collection: str, *rights: Right) -> AccessRole:
    return AccessRole(
        name=name,
        mode=Mode.FULL,
        collections=Collections.SELECTED,
        select=(Name(collection),),
        rights=frozenset(rights),
    )


def _client(database: AsyncDatabase[Any], *roles: AccessRole) -> Toolbox:
    """The tools of a client who holds these roles together."""
    session = Session(
        database,
        Privileges(),
        MemoryAudit(),
        QueryStore(),
        McpConfig(run=RunMode.LOCAL),
        [Mug],
    )
    person = effective(list(roles))
    return session.toolbox(
        session.config.model_copy(update={"mode": person.top_mode()}),
        auth="stdio",
        person=person,
        principal=Principal.owner(source="mcp"),
    )


INSERT = {
    "way": "object",
    "step": "insert",
    "collection": "wv_mugs",
    "documents": [{"colour": "green"}],
}
CHANGE_QUERY = {
    "way": "query",
    "step": "update",
    "collection": "wv_mugs",
    "filter": {"colour": "blue"},
    "update": {"$set": {"colour": "green"}},
    "expected_count": 1,
}
CHANGE_OBJECT = {
    "way": "object",
    "step": "change",
    "collection": "wv_mugs",
    "filter": {"colour": "blue"},
    "set": {"colour": "green"},
    "expected_count": 1,
}
DELETE = {
    "way": "query",
    "step": "delete",
    "collection": "wv_mugs",
    "filter": {"colour": "blue"},
    "expected_count": 1,
}
RESTORE = {
    "way": "object",
    "step": "restore",
    "collection": "wv_mugs",
    "filter": {"colour": "blue"},
    "expected_count": 1,
}
# the client may view another collection, so the tool is offered and the
# refusal is about the collection it holds no view of
ONLY = {
    "insert": ((Right.CREATE,), INSERT),
    "update": ((Right.EDIT,), CHANGE_QUERY),
    "change": ((Right.EDIT,), CHANGE_OBJECT),
    "delete": ((Right.DELETE,), DELETE),
    "restore": ((Right.DELETE,), RESTORE),
}


@pytest.mark.parametrize("step", sorted(ONLY))
async def test_a_write_right_without_the_view_is_refused(step: str) -> None:
    grant, arguments = ONLY[step]
    async with scratch_database("wv_mcp") as database:
        await init_on(database, Mug, skip_indexes=True)
        await database["wv_mugs"].insert_many(
            [{"colour": "blue"}, {"colour": "red"}]
        )
        answer = await _client(
            database,
            _role("sees", "wv_other", Right.READ),
            _role("writes", "wv_mugs", *grant),
        ).call("change", arguments)
        assert_refused(answer, "needs view")
        assert await database["wv_mugs"].count_documents({}) == 2
        assert (
            await database["wv_mugs"].count_documents({"colour": "blue"}) == 1
        )


async def test_the_refusal_is_the_same_sentence_for_every_write() -> None:
    errors = set()
    async with scratch_database("wv_same") as database:
        await init_on(database, Mug, skip_indexes=True)
        for grant, arguments in (ONLY["insert"], ONLY["delete"]):
            answer = await _client(
                database,
                _role("sees", "wv_other", Right.READ),
                _role("writes", "wv_mugs", *grant),
            ).call("change", arguments)
            errors.add(answer["error"].split(" needs ")[1])
    assert len(errors) == 1


async def test_a_write_with_the_view_still_works() -> None:
    async with scratch_database("wv_ok") as database:
        await init_on(database, Mug, skip_indexes=True)
        box = LocalAssistant(database, "wv_mugs:view,insert", models=[Mug])
        answer: dict[str, Any] = await box.call("change", INSERT)
        assert answer["affected"] == 1


@pytest.mark.parametrize("grant", ["wv_mugs:insert", "wv_mugs:delete"])
async def test_the_change_tool_is_not_offered_without_the_view(
    grant: str,
) -> None:
    async with scratch_database("wv_tools") as database:
        await init_on(database, Mug, skip_indexes=True)
        box = LocalAssistant(database, grant, models=[Mug])
        assert "change" not in box.tools
        box = LocalAssistant(database, grant + ",view", models=[Mug])
        assert "change" in box.tools
