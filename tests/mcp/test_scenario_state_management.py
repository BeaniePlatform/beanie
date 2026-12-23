"""Scenarios of the MCP tools on models with and without state management."""

from __future__ import annotations

import pytest

from beanie import Document
from tests.support.database import init_on, scratch_database
from tests.support.mcp import LocalAssistant

pytestmark = pytest.mark.scenario

ALL = "*:view,query,add,change,delete"


class Stateless(Document):
    n: int = 0

    class Settings:
        name = "sm_stateless"


class Stateful(Document):
    n: int = 0

    class Settings:
        name = "sm_stateful"
        use_state_management = True


async def test_mcp_23_a_model_without_state_management_is_changed_by_object_and_by_query() -> (
    None
):
    async with scratch_database("mcp_state") as db:
        await init_on(db, Stateless, Stateful, skip_indexes=True)
        box = LocalAssistant(db, ALL, models=[Stateless, Stateful])

        described = await box.call("describe", {"topic": "models"})
        assert described["ok"] is True, described
        flags = {
            row["collection"]: row["state_management"]
            for row in described["models"]
        }
        assert flags == {"sm_stateless": False, "sm_stateful": True}

        # a model that is saved whole needs no state management: the change by
        # object is made on both
        for name in ("sm_stateless", "sm_stateful"):
            await db[name].insert_one({"n": 1})
            row = await db[name].find_one({})
            assert row is not None
            changed = await box.call(
                "change",
                {
                    "way": "object",
                    "step": "change",
                    "collection": name,
                    "filter": {"_id": str(row["_id"])},
                    "set": {"n": 2},
                },
            )
            assert changed["ok"] is True, (name, changed)
            assert changed["affected"] == 1
            assert (await db[name].find_one({"_id": row["_id"]})) == {
                "_id": row["_id"],
                "n": 2,
            }

        by_query = await box.call(
            "change",
            {
                "way": "query",
                "step": "update",
                "collection": "sm_stateless",
                "filter": {"n": 2},
                "update": {"$set": {"n": 3}},
            },
        )
        assert by_query["ok"] is True, by_query
        assert by_query["affected"] == 1
        stored = await db["sm_stateless"].find_one({})
        assert stored is not None
        assert stored["n"] == 3
