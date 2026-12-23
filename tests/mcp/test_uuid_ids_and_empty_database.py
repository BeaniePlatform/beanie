"""UUID ids through the tools, a model with no collection yet, and the tools a read-only client sees."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID, uuid4

import pytest
from bson import Binary
from pydantic import Field
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._codec.ejson import to_ejson
from beanie._modes import Mode
from beanie._rights import Right
from beanie.auth import ADMINISTRATOR, TokenLimit
from beanie.platform.access import AccessRole, Collections, Principal
from beanie.platform.access._policy import Policy
from beanie.platform.mcp import McpConfig
from beanie.platform.mcp._runtime import policy_for
from tests.support.database import init_on, scratch_database
from tests.support.mcp import LocalAssistant

pytestmark = pytest.mark.feature

CORR = "00000000-0000-0000-0000-00000000004d"


class Trace(Document):
    id: UUID = Field(default_factory=uuid4)
    corr_id: UUID
    label: str = ""

    class Settings:
        name = "uuid_traces"


class Memo(Document):
    title: str

    class Settings:
        name = "fresh_memos"


@pytest.fixture
async def fresh() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("mcp_uuid") as db:
        await init_on(db, Trace, Memo, skip_indexes=True)
        yield db


GRANT = "uuid_traces:view,query,add,change,delete"


async def test_a_uuid_id_and_field_are_read_as_text_and_matched_back(
    fresh: AsyncDatabase[Any],
) -> None:
    box = LocalAssistant(fresh, GRANT, models=[Trace])
    added = await box.call(
        "change",
        {
            "way": "object",
            "step": "insert",
            "collection": "uuid_traces",
            "documents": [{"corr_id": CORR}],
        },
    )
    assert added["ok"] is True, added
    read = await box.call(
        "query", {"collection": "uuid_traces", "pipeline": []}
    )
    (row,) = read["documents"]
    assert row["corr_id"] == CORR
    assert isinstance(row["_id"], str)
    assert UUID(row["_id"]).version == 4
    again = await box.call(
        "query",
        {
            "collection": "uuid_traces",
            "pipeline": [{"$match": {"_id": row["_id"]}}],
        },
    )
    assert [r["_id"] for r in again["documents"]] == [row["_id"]]
    changed = await box.call(
        "change",
        {
            "way": "query",
            "step": "update",
            "collection": "uuid_traces",
            "filter": {"_id": row["_id"]},
            "update": {"$set": {"label": "seen"}},
            "expected_count": 1,
        },
    )
    assert changed["ok"] is True, changed
    assert changed["affected"] == 1


async def test_a_collection_with_a_model_and_no_document_is_known(
    fresh: AsyncDatabase[Any],
) -> None:
    assert "fresh_memos" not in await fresh.list_collection_names()
    box = LocalAssistant(fresh, "*:view,query,add", models=[Memo])
    described = await box.call(
        "describe", {"topic": "collection", "collection": "fresh_memos"}
    )
    assert described["documents"] == 0
    assert "title" in str(described)
    queried = await box.call("query", {"code": "Memo.find()"})
    assert queried["ok"] is True, queried
    assert queried["documents"] == []
    saved = await box.call(
        "saved",
        {
            "action": "save",
            "name": "all_memos",
            "collection": "fresh_memos",
            "pipeline": [],
        },
    )
    assert saved == {"saved_as": "all_memos"} or saved.get("ok") is True


def test_a_client_without_a_write_right_is_not_offered_change(
    fresh: AsyncDatabase[Any],
) -> None:
    role = AccessRole(
        name="reader",
        mode=Mode.FULL,
        collections=Collections.ALL,
        rights=frozenset({Right.READ, Right.QUERY}),
    )
    box = LocalAssistant(fresh, role, models=[Memo])
    assert "change" not in box.tools


async def test_a_token_without_a_write_right_is_not_offered_change(
    fresh: AsyncDatabase[Any],
) -> None:
    box = LocalAssistant(fresh, "*:view,query", models=[Memo])
    person = Principal.of(
        "root",
        [ADMINISTRATOR],
        limit=TokenLimit(mode=Mode.FULL, rights={Right.READ, Right.QUERY}),
    )
    config, _ = policy_for(McpConfig(mode=Mode.FULL), person)
    served = box.session.toolbox(
        config, person=person.effective, principal=person
    )
    assert [tool.name for tool in served.tools()] == [
        "describe",
        "query",
        "saved",
    ]
    writes = await served.call("describe", {"topic": "writes"})
    assert "insert" not in str(writes)


def test_a_binary_that_is_no_uuid_stays_base64_and_a_uuid_binary_is_text() -> (
    None
):
    assert to_ejson(Binary(b"abc")) == "YWJj"
    assert to_ejson(Binary.from_uuid(UUID(int=77))) == CORR
    assert (
        to_ejson(Binary(b"0123456789abcdef", 5)) == "MDEyMzQ1Njc4OWFiY2RlZg=="
    )


def test_a_policy_without_a_person_offers_what_its_mode_allows() -> None:
    assert Policy(mode=Mode.NO_DELETE).rights_anywhere() == (
        Mode.NO_DELETE.rights
    )
