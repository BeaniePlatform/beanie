"""Scenarios at the edges of the MCP tools: a document over the response limit, an empty result, 100 saved queries."""

from __future__ import annotations

import json
from typing import Any

import mcp
import pytest

from beanie import Document
from beanie._modes import Mode
from beanie.platform.access._accounts import SERVICE_COLLECTION
from beanie.platform.access._audit import MemoryAudit
from beanie.platform.access._journal import Journal, journal_collection
from beanie.platform.access._policy import Policy
from beanie.platform.access._service import DataService
from beanie.platform.explore._store import QueryStore
from beanie.platform.mcp import _server as server_module
from beanie.platform.mcp._toolbox import Toolbox
from tests.support.database import init_on, scratch_database
from tests.support.mcp import assert_refused

pytestmark = pytest.mark.scenario


class Order(Document):
    total: int = 0
    parts: list[str] = []

    class Settings:
        name = "orders"


class EmptyOrder(Document):
    total: int = 0

    class Settings:
        name = "empty_orders"


class SpacedPart(Document):
    size: int = 0

    class Settings:
        name = "my coll"


async def test_mcp_72_an_oversized_document_an_empty_count_and_a_write_that_matches_nothing() -> (
    None
):
    async with scratch_database("mcp_edges") as db:
        await init_on(db, Order, EmptyOrder, skip_indexes=True)
        await db["orders"].insert_one({"total": 1, "parts": ["p" * 100] * 100})
        journal = Journal(db, SERVICE_COLLECTION)
        box = Toolbox(
            DataService(
                db,
                Policy(mode=Mode.FULL, max_response_bytes=3000),
                audit=MemoryAudit(),
                models={"orders": Order, "empty_orders": EmptyOrder},
                journal=journal,
            )
        )

        # the one document is larger than the response limit: nothing is cut in half
        big = await box.call("query", {"collection": "orders", "pipeline": []})
        assert big["ok"] is True
        assert big["documents"] == []
        assert big["count"] == 0
        assert big["truncated"] is True
        assert big["exact"] is False
        assert big["notes"] == [
            "the result was cut at the response size limit (3000 bytes)",
            "one document is larger than the response limit; project only "
            "the fields you need",
        ]
        projected = await box.call(
            "query",
            {
                "collection": "orders",
                "pipeline": [{"$project": {"total": 1}}],
            },
        )
        assert [d["total"] for d in projected["documents"]] == [1]
        assert projected["truncated"] is False

        # a $count over no rows gives no row; Frame's count() gives a row with 0
        by_pipeline = await box.call(
            "query",
            {"collection": "empty_orders", "pipeline": [{"$count": "n"}]},
        )
        assert by_pipeline["ok"] is True
        assert by_pipeline["documents"] == []
        assert by_pipeline["count"] == 0
        by_frame = await box.call(
            "query", {"code": 'frame("empty_orders").count()'}
        )
        assert by_frame["ok"] is True
        assert by_frame["documents"] == [{"count": 0}]
        assert by_frame["count"] == 1

        # a change that matches no row says so and leaves no journal entry
        for request in (
            {
                "way": "query",
                "step": "update",
                "filter": {"total": 99},
                "update": {"$set": {"total": 2}},
            },
            {
                "way": "object",
                "step": "change",
                "filter": {"total": 99},
                "set": {"total": 2},
            },
        ):
            nothing = await box.call(
                "change", {**request, "collection": "orders"}
            )
            assert nothing["ok"] is True
            assert (nothing["matched"], nothing["affected"]) == (0, 0)
            assert nothing["ids"] == []
        assert (
            await db[journal_collection(SERVICE_COLLECTION)].count_documents(
                {"security": False}
            )
            == 0
        )
        stored = await db["orders"].find_one({})
        assert stored is not None
        assert stored["total"] == 1


async def test_mcp_73_a_hundred_saved_queries_are_the_limit_and_names_and_uris_stay_exact() -> (
    None
):
    async with scratch_database("mcp_saved_edges") as db:
        await init_on(db, Order, SpacedPart, skip_indexes=True)
        models: dict[str, type[Document]] = {
            "orders": Order,
            "my coll": SpacedPart,
        }
        store = QueryStore()

        def box(owner: str, *, admin: bool = False) -> Toolbox:
            return Toolbox(
                DataService(db, Policy(mode=Mode.READ_ONLY), models=models),
                store=store,
                owner=owner,
                owner_name=owner,
                admin=admin,
            )

        ann, bob, root = box("ann"), box("bob"), box("root", admin=True)

        def keep(name: str) -> dict[str, Any]:
            return {
                "action": "save",
                "name": name,
                "collection": "orders",
                "pipeline": [],
            }

        for number in range(99):
            kept = await ann.call("saved", keep(f"q{number:03}"))
            assert kept == {"ok": True, "saved_as": f"q{number:03}"}
        assert await ann.call("saved", keep("dup")) == {
            "ok": True,
            "saved_as": "dup",
        }
        # at 100 a name she has is replaced; a new name is refused
        assert await ann.call("saved", keep("q050")) == {
            "ok": True,
            "saved_as": "q050",
        }
        refused = await ann.call("saved", keep("one_more"))
        assert_refused(refused)
        assert refused["error"] == (
            "you keep 100 saved queries, the most there can be is 100"
        )
        assert refused["hint"].startswith("Delete a saved query")

        # bob keeps 25 queries, one of them with the name of ann's
        for number in range(24):
            assert (await bob.call("saved", keep(f"r{number:02}")))["ok"]
        assert (await bob.call("saved", keep("dup")))["ok"]

        # the administrator names a query by its owner when two share a name
        listed = await root.call("saved", {"action": "list"})
        names = [q["name"] for q in listed["queries"]]
        assert [n for n in names if n.endswith("dup")] == [
            "ann/dup",
            "bob/dup",
        ]
        assert len(names) == 100 + 25
        for owner in ("ann", "bob"):
            shown = await root.call(
                "saved", {"action": "show", "name": f"{owner}/dup"}
            )
            assert shown["ok"] is True
            assert shown["owner"] == owner
        ambiguous = await root.call("saved", {"action": "show", "name": "dup"})
        assert_refused(ambiguous)
        assert ambiguous["error"] == "several saved queries are named 'dup'"
        assert (
            ambiguous["hint"] == "Say which one: ann (ann/dup), bob (bob/dup)."
        )

        # a missing name lists 20 names and says how many are left out
        missing = await bob.call("saved", {"action": "show", "name": "nope"})
        assert_refused(missing)
        assert missing["error"] == "no saved query 'nope'"
        assert missing["hint"] == (
            "Saved queries: "
            + ", ".join(
                [
                    "dup",
                    *(f"r{number:02}" for number in range(19)),
                ]
            )
            + ", ... and 5 more."
        )

        # a collection with a space in its name is read by its encoded address
        server = server_module.build_server(ann, name="t", version="1")
        async with mcp.Client(server) as client:
            read = await client.read_resource("beanie://collection/my%20coll")
        [content] = read.contents
        assert isinstance(content, mcp.types.TextResourceContents)
        card = json.loads(content.text)
        assert card["ok"] is True
        assert card["collection"] == "my coll"
        assert [f["path"] for f in card["fields"]] == ["size"]
