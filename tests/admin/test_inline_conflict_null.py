"""A conflict of the in place editor says whether the value that is stored now is a null."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie.actions import SaveChanges, before_event
from beanie.platform.admin import ModelAdmin
from tests.support.admin import EMBEDDED_TOKEN, SessionClient
from tests.support.database import init_on

pytestmark = pytest.mark.feature


class Cleared(Document):
    """Someone else sets the note to null between the load and the write."""

    title: str
    note: str | None = None

    class Settings:
        name = "icn_cleared"
        use_revision = True
        use_state_management = True

    @before_event(SaveChanges)
    async def race(self) -> None:
        await Cleared.find({"_id": self.id}).update({"$set": {"note": None}})


class Rewritten(Document):
    """Someone else writes a text into the note between the load and the write."""

    title: str
    note: str | None = None

    class Settings:
        name = "icn_rewritten"
        use_revision = True
        use_state_management = True

    @before_event(SaveChanges)
    async def race(self) -> None:
        await Rewritten.find({"_id": self.id}).update(
            {"$set": {"note": "theirs"}}
        )


class ClearedAdmin(ModelAdmin):
    run_hooks = True


class RewrittenAdmin(ModelAdmin):
    run_hooks = True


@pytest.fixture
async def panel(
    scratch_db: AsyncDatabase[Any], make_embedded_client: Callable[..., Any]
) -> SessionClient:
    await init_on(scratch_db, Cleared, Rewritten)
    client: SessionClient = await make_embedded_client(
        {},
        models=[Cleared, Rewritten],
        registry={Cleared: ClearedAdmin, Rewritten: RewrittenAdmin},
    )
    return client


@pytest.mark.parametrize(
    "model, collection, current, null",
    [
        (Cleared, "icn_cleared", "", True),
        (Rewritten, "icn_rewritten", "theirs", False),
    ],
)
async def test_a_conflict_says_whether_the_stored_value_is_a_null(
    panel: SessionClient,
    model: type[Document],
    collection: str,
    current: str,
    null: bool,
) -> None:
    client = panel
    made = await model.model_validate({"title": "t", "note": "mine"}).insert()
    reply = await client.post(
        f"/c/{collection}/inline",
        json={
            "documents": [
                {
                    "id": str(made.id),
                    "fields": [
                        {"name": "note", "old": "mine", "new": "other"}
                    ],
                }
            ]
        },
        headers=EMBEDDED_TOKEN,
    )
    [result] = reply.json()["results"]
    assert result["status"] == "conflict"
    [conflict] = result["conflicts"]
    assert conflict["name"] == "note"
    assert conflict["null"] is null
    assert conflict["current"] == (current or "null")
