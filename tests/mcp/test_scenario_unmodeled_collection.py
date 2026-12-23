"""Scenario: a collection with no model is named at start and stays out of every tool."""

from __future__ import annotations

import logging

import pytest

from beanie import Document
from beanie._modes import Mode
from beanie._rights import Right
from beanie.platform.access import AccessRole, Collections
from beanie.platform.mcp import McpConfig, open_session
from tests.support.database import init_on, scratch_database, server_dsn
from tests.support.mcp import assert_refused

pytestmark = pytest.mark.scenario

pytest.importorskip("mcp")


class Order(Document):
    status: str = ""

    class Settings:
        name = "orders"


FULL = AccessRole(
    name="local",
    mode=Mode.FULL,
    collections=Collections.ALL,
    rights=frozenset(
        {Right.READ, Right.QUERY, Right.CREATE, Right.EDIT, Right.DELETE}
    ),
)


async def test_mcp_46_a_collection_without_a_model_is_warned_about_and_unreachable(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async with scratch_database("mcp_unmodeled") as db:
        await init_on(db, Order, skip_indexes=True)
        await db["orders"].insert_one({"status": "paid"})
        await db["tmp_import"].insert_one({"status": "paid", "secret": "zz"})
        with caplog.at_level(logging.WARNING, logger="beanie.platform.access"):
            async with open_session(
                server_dsn(),
                db.name,
                McpConfig(local_role=FULL),
                models=[Order],
            ) as session:
                box = session.local_toolbox()
                warned = [
                    r.getMessage()
                    for r in caplog.records
                    if "without a model" in r.getMessage()
                ]
                assert len(warned) == 1
                assert "tmp_import" in warned[0]
                assert "orders" not in warned[0].split(": ", 1)[1]
                page = await box.call("describe", {})
                assert [c["name"] for c in page["collections"]] == ["orders"]
                join = {
                    "from": "tmp_import",
                    "localField": "status",
                    "foreignField": "status",
                    "as": "other",
                }
                answers = {
                    "query": await box.call(
                        "query", {"collection": "tmp_import", "pipeline": []}
                    ),
                    "change": await box.call(
                        "change",
                        {
                            "way": "object",
                            "step": "insert",
                            "collection": "tmp_import",
                            "documents": [{"status": "new"}],
                        },
                    ),
                    "lookup": await box.call(
                        "query",
                        {
                            "collection": "orders",
                            "pipeline": [{"$lookup": join}],
                        },
                    ),
                    "union": await box.call(
                        "query",
                        {
                            "collection": "orders",
                            "pipeline": [
                                {"$unionWith": {"coll": "tmp_import"}}
                            ],
                        },
                    ),
                }
                for name, answer in answers.items():
                    assert_refused(answer, "tmp_import")
                    assert "--models" in answer["hint"], name
                    assert "zz" not in str(answer)
        assert await db["tmp_import"].count_documents({}) == 1
