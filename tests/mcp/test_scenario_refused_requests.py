"""Scenarios of requests the MCP tools refuse before the database: wrong types, joins, huge numbers, deep nesting."""

from __future__ import annotations

from typing import Any

import pytest

from beanie import Document
from tests.support.database import init_on, scratch_database
from tests.support.mcp import LocalAssistant, assert_refused

pytestmark = pytest.mark.scenario

ALL = "*:view,query,add,change,delete"


class Order(Document):
    total: int = 0
    status: str = ""

    class Settings:
        name = "orders"


class Blob(Document):
    data: dict[str, Any] = {}

    class Settings:
        name = "blobs"


class Memo(Document):
    text: str = ""

    class Settings:
        name = "memos"


UPDATE = {
    "way": "query",
    "step": "update",
    "collection": "orders",
    "filter": {},
    "update": {"$set": {"total": 99}},
}


async def test_mcp_47_wrong_types_and_unknown_arguments_are_refused_before_the_database() -> (
    None
):
    async with scratch_database("mcp_refused_args") as db:
        await init_on(db, Order, skip_indexes=True)
        await db["orders"].insert_one({"total": 1, "status": "paid"})
        box = LocalAssistant(db, ALL, models=[Order])
        read = {"collection": "orders", "pipeline": []}

        # a flag must be a real boolean, a count a real whole number
        flag_as_text = await box.call("change", {**UPDATE, "dry_run": "false"})
        assert_refused(flag_as_text, "'dry_run' must be true or false")
        assert flag_as_text["hint"] == (
            "Pass 'dry_run' as true or false, not as another type "
            "(a flag is `true` or `false` without quotes)."
        )
        flag_as_number = await box.call("query", {**read, "with_deleted": 1})
        assert_refused(flag_as_number, "'with_deleted' must be true or false")
        count_as_text = await box.call(
            "change", {**UPDATE, "expected_count": "1"}
        )
        assert_refused(
            count_as_text, "'expected_count' must be a whole number"
        )
        assert count_as_text["hint"] == (
            "Pass 'expected_count' as a whole number, not as another type."
        )
        for tool, request in (
            ("query", {"collection": 123, "pipeline": []}),
            ("change", {**UPDATE, "collection": 123}),
        ):
            wrong_name = await box.call(tool, request)
            assert_refused(wrong_name, "'collection' must be text")
            assert wrong_name["hint"] == (
                "Pass 'collection' as text, not as another type."
            )

        # an unknown argument is named; a near miss is corrected
        near_miss = await box.call("change", {**UPDATE, "dryRun": True})
        assert_refused(near_miss, "no argument 'dryRun'")
        assert near_miss["error"].endswith("did you mean 'dry_run'?")
        assert near_miss["hint"].startswith(
            "Arguments: way, step, collection, documents, filter, update"
        )
        unknown_read = await box.call("query", {**read, "dryRun": True})
        assert_refused(
            unknown_read, "the tool 'query' has no argument 'dryRun'"
        )
        assert "did you mean" not in unknown_read["error"]

        # an argument that moved to another tool says where
        moved_requests: list[tuple[str, dict[str, Any]]] = [
            ("query", {**read, "save_as": "x"}),
            ("change", {**UPDATE, "save_as": "x"}),
        ]
        for tool, request in moved_requests:
            moved = await box.call(tool, request)
            assert_refused(
                moved, f"the tool '{tool}' has no argument 'save_as'"
            )
            assert moved["hint"] == (
                "To keep a query use the tool 'saved' with the action 'save', "
                "a name and the same query."
            )

        # an optional argument given as null counts as omitted
        no_limit = await box.call("query", {**read, "limit": None})
        assert no_limit["ok"] is True, no_limit
        assert no_limit["limit"] == 20
        assert [d["total"] for d in no_limit["documents"]] == [1]

        # nothing above reached the stored row
        stored = await db["orders"].find_one({})
        assert stored is not None
        assert (stored["total"], stored["status"]) == (1, "paid")
        assert await db["orders"].count_documents({}) == 1


async def test_mcp_49_cross_database_joins_mixed_query_sources_and_huge_integers_are_refused() -> (
    None
):
    async with scratch_database("mcp_refused_query") as db:
        await init_on(db, Order, skip_indexes=True)
        await db["orders"].insert_one({"total": 1, "status": "paid"})
        box = LocalAssistant(db, "orders:view,query", models=[Order])

        for stage, name in (
            (
                {
                    "$lookup": {
                        "from": {"db": "other_db", "coll": "orders"},
                        "pipeline": [],
                        "as": "other",
                    }
                },
                "$lookup",
            ),
            (
                {"$unionWith": {"db": "other_db", "coll": "orders"}},
                "$unionWith",
            ),
        ):
            crossed = await box.call(
                "query", {"collection": "orders", "pipeline": [stage]}
            )
            assert_refused(crossed)
            assert crossed["error"] == (
                f"{name} cannot use another database ('other_db'): only the "
                "current database is available"
            )
            assert (
                crossed["hint"]
                == "Name just the collection, without a database."
            )

        for other in ({"code": "1"}, {"recipe": "top_values"}, {"saved": "q"}):
            mixed = await box.call(
                "query", {"collection": "orders", "pipeline": [], **other}
            )
            assert_refused(mixed)
            assert mixed["error"] == (
                "query needs exactly one of collection (with pipeline), code, "
                "recipe or saved"
            )
            assert mixed["hint"] == (
                "Use 'collection' with 'pipeline' for a query, 'code' for "
                "Beanie or Frame code, 'recipe' with 'args' for a ready-made "
                "question, or 'saved' for a name."
            )

        huge = await box.call(
            "query",
            {
                "collection": "orders",
                "pipeline": [{"$match": {"total": 10**20}}],
            },
        )
        assert_refused(huge)
        assert huge["error"] == (
            "pipeline[0]: the number 100000000000000000000 is outside the "
            "range of a whole number (int64)"
        )
        assert huge["hint"] == (
            "Use a whole number from -9223372036854775808 to "
            "9223372036854775807, or a decimal number (for example 1e30)."
        )
        # the largest whole number still goes through
        largest = await box.call(
            "query",
            {
                "collection": "orders",
                "pipeline": [{"$match": {"total": 2**63 - 1}}],
            },
        )
        assert largest["ok"] is True
        assert largest["documents"] == []


def _levels(depth: int) -> dict[str, Any]:
    """An object holding exactly `depth` levels of objects."""
    value: dict[str, Any] = {}
    for _ in range(depth - 1):
        value = {"d": value}
    return value


async def test_mcp_76_unicode_round_trips_and_a_hundred_levels_are_the_limit() -> (
    None
):
    async with scratch_database("mcp_unicode_depth") as db:
        await init_on(db, Memo, Blob, skip_indexes=True)
        box = LocalAssistant(db, ALL, models=[Memo, Blob])
        texts = [
            "café 日本語",
            "\U0001f600\U0001f468‍\U0001f469‍\U0001f467",
            "مرحبا ‮ right-to-left ‬",
            "nul \x00 bell \x07 tab \t newline \n",
        ]
        added = await box.call(
            "change",
            {
                "way": "object",
                "step": "insert",
                "collection": "memos",
                "documents": [{"text": text} for text in texts],
            },
        )
        assert added["ok"] is True, added
        # the database holds the exact text, control characters included
        stored = [
            row["text"] async for row in db["memos"].find({}).sort("_id")
        ]
        assert stored == texts
        read = await box.call(
            "query",
            {"collection": "memos", "pipeline": [{"$sort": {"_id": 1}}]},
        )
        assert [d["text"] for d in read["documents"]] == texts

        # `data` sits one level below the document: 99 levels inside it make 100
        fits = await box.call(
            "change",
            {
                "way": "object",
                "step": "insert",
                "collection": "blobs",
                "documents": [{"data": _levels(99)}],
            },
        )
        assert fits["ok"] is True, fits
        too_deep = await box.call(
            "change",
            {
                "way": "object",
                "step": "insert",
                "collection": "blobs",
                "documents": [{"data": _levels(100)}],
            },
        )
        assert_refused(too_deep)
        assert too_deep["error"] == "the value is nested more than 100 levels"
        assert too_deep["hint"] == (
            "A document holds at most 100 levels of objects and lists; send a "
            "shallower value."
        )
        assert await db["blobs"].count_documents({}) == 1

        deep_pipeline = await box.call(
            "query",
            {
                "collection": "blobs",
                "pipeline": [
                    {"$addFields": {"x": {"$literal": _levels(101)}}}
                ],
            },
        )
        assert_refused(deep_pipeline)
        assert deep_pipeline["error"] == (
            "pipeline: the pipeline is nested more than 100 levels deep"
        )
        assert deep_pipeline["hint"] == (
            "Flatten the stages and the conditions; a real pipeline does not "
            "need more than 100 levels."
        )
