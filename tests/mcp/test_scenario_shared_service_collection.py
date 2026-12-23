"""End-to-end scenarios of the admin panel and the MCP server on one database and one service collection."""

from __future__ import annotations

import asyncio
import datetime as dt
import html
import json
import re
from typing import Any

import httpx2
import pytest
from click.testing import CliRunner

from beanie import Document
from beanie._modes import Mode
from beanie.auth import ADMINISTRATOR
from beanie.executors.cli import cli
from beanie.platform.access import RunMode
from beanie.platform.access._accounts import SERVICE_COLLECTION, Accounts
from beanie.platform.access._audit import MemoryAudit
from beanie.platform.access._collection_rules import CollectionRules
from beanie.platform.access._journal import journal_collection
from beanie.platform.access._presets import preset
from beanie.platform.access._saved_queries import ServiceBacking
from beanie.platform.admin import AdminConfig
from beanie.platform.admin._sessions import login_csrf
from beanie.platform.explore._store import QueryStore
from beanie.platform.mcp import McpConfig
from tests.support.admin import (
    SERVER_SECRET,
    AdminClient,
    csrf_from_html,
    open_admin_client,
)
from tests.support.admin_flow import edit_inline, notice_of
from tests.support.database import init_on, scratch_database, server_dsn
from tests.support.mcp import connected, serving
from tests.support.servers import LOCALHOST

pytestmark = [pytest.mark.scenario, pytest.mark.e2e]

PASSWORD = "a long password"
REFRESH = 2.2
"""A little more than the seconds after which a store reads the database again."""


class Order(Document):
    n: int = 0

    class Settings:
        name = "orders"


async def _tool(
    session: Any, tool: str, arguments: dict[str, Any]
) -> dict[str, Any]:
    result = await session.call_tool(tool, arguments)
    answer: dict[str, Any] = json.loads(result.content[0].text)
    return answer


def _words(page: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html.unescape(page)))


async def _visit(first: AdminClient, name: str) -> AdminClient:
    """A client of the same panel as `first`, signed in as `name`."""
    client = AdminClient(
        transport=httpx2.ASGITransport(app=first.app),
        base_url="http://testserver",
        headers={"Host": LOCALHOST},
    )
    client.app = first.app
    signed = await client.post(
        "/login",
        data={"username": name, "password": PASSWORD},
        headers={"x-csrf-token": login_csrf(SERVER_SECRET)},
    )
    assert signed.status_code == 303
    page = await client.get("/")
    client.headers["x-csrf-token"] = csrf_from_html(page.text)
    return client


async def test_mcp_64_saved_queries_are_seen_kept_and_refused_alike_on_the_panel_and_in_the_tools() -> (
    None
):
    mcp_config = McpConfig(mode=Mode.READ_ONLY, run=RunMode.SERVER)
    panel_config = AdminConfig(
        run=RunMode.SERVER, secret=SERVER_SECRET, secure_cookies=False
    )
    reading = {"collection": "orders", "pipeline": [{"$match": {"n": 1}}]}
    async with scratch_database("mcp_shared_saved") as db:
        await init_on(db, Order, skip_indexes=True)
        accounts = Accounts(db)
        await accounts._start(indexes=True)
        viewer = preset("viewer").role("viewer")
        await accounts.create_role(viewer)
        await accounts.create_user(
            "root", [ADMINISTRATOR.name], password=PASSWORD
        )
        await accounts.create_user("ann", [viewer.name], password=PASSWORD)
        await accounts.create_user("bob", [viewer.name], password=PASSWORD)

        async with open_admin_client(
            db, config=panel_config, signed_in=False, models=[Order]
        ) as first:
            store = QueryStore(
                backing=ServiceBacking(db, mcp_config.service_collection)
            )
            async with serving(
                db, mcp_config, MemoryAudit(), models=[Order], store=store
            ) as (url, mcp_accounts):
                secrets = {
                    name: (await mcp_accounts.create_token(name, "laptop"))[0]
                    for name in ("ann", "bob", "root")
                }
                async with (
                    connected(url, secrets["ann"]) as ann_tools,
                    connected(url, secrets["bob"]) as bob_tools,
                    connected(url, secrets["root"]) as root_tools,
                ):
                    # 1. ann keeps a query through the tools
                    kept = await _tool(
                        ann_tools,
                        "saved",
                        {"action": "save", "name": "q1", **reading},
                    )
                    assert kept == {"ok": True, "saved_as": "q1"}
                    await asyncio.sleep(REFRESH)

                    # 2. the panel shows it to ann and to the administrator only
                    ann = await _visit(first, "ann")
                    bob = await _visit(first, "bob")
                    root = await _visit(first, "root")
                    for person, sees in (
                        (ann, True),
                        (bob, False),
                        (root, True),
                    ):
                        listing = await person.get("/c/orders/query")
                        assert ("q1" in listing.text) is sees
                        used = await person.get("/c/orders/query?use=q1")
                        assert (
                            '{"$match": {"n": 1}}' in html.unescape(used.text)
                        ) is sees
                    assert "q1 ann" in _words(
                        (await root.get("/c/orders/query")).text
                    )

                    # 3. ann keeps a second query on the panel; the tools list and run it
                    saved_in_panel = await ann.post(
                        "/c/orders/query/save",
                        data={
                            "q": json.dumps(
                                {
                                    "collection": "orders",
                                    "pipeline": [{"$match": {"n": 2}}],
                                }
                            ),
                            "name": "q2",
                        },
                    )
                    assert saved_in_panel.status_code == 303
                    await asyncio.sleep(REFRESH)
                    listed = await _tool(
                        ann_tools, "saved", {"action": "list"}
                    )
                    assert [q["name"] for q in listed["queries"]] == [
                        "q1",
                        "q2",
                    ]
                    ran = await _tool(ann_tools, "query", {"saved": "q2"})
                    assert ran["ok"] is True
                    assert ran["query"]["pipeline"] == [{"$match": {"n": 2}}]
                    assert (
                        await _tool(bob_tools, "saved", {"action": "list"})
                    )["queries"] == []
                    by_root = await _tool(
                        root_tools, "saved", {"action": "list"}
                    )
                    # a token is never an administrator: only the panel
                    # session of root sees the queries of others
                    assert by_root["queries"] == []
                    stored = {
                        row["name"]: row["owner_name"]
                        async for row in db[
                            f"{SERVICE_COLLECTION}_saved_queries"
                        ].find({})
                    }
                    assert stored == {"q1": "ann", "q2": "ann"}

                    # 4. a query that writes is refused by both
                    writing = {
                        "collection": "orders",
                        "pipeline": [{"$out": "elsewhere"}],
                    }
                    by_tool = await _tool(
                        ann_tools,
                        "saved",
                        {"action": "save", "name": "bad", **writing},
                    )
                    by_panel = await ann.post(
                        "/c/orders/query/save",
                        data={"q": json.dumps(writing), "name": "bad"},
                    )
                    assert by_tool["ok"] is False
                    assert by_tool["error"] == (
                        "queries only read; a query that writes "
                        "($out, $merge) is neither run nor saved"
                    )
                    assert by_panel.status_code == 400
                    # both refuse with the same words
                    assert "neither run nor saved" in notice_of(by_panel.text)

                    # 5. the hundred and first query is refused by both
                    for number in range(98):
                        filled = await _tool(
                            ann_tools,
                            "saved",
                            {
                                "action": "save",
                                "name": f"f{number:02}",
                                **reading,
                            },
                        )
                        assert filled["ok"] is True, filled
                    over_by_tool = await _tool(
                        ann_tools,
                        "saved",
                        {"action": "save", "name": "one_more", **reading},
                    )
                    over_by_panel = await ann.post(
                        "/c/orders/query/save",
                        data={"q": json.dumps(reading), "name": "one_more"},
                    )
        assert over_by_tool["ok"] is False
        assert over_by_tool["error"] == (
            "you keep 100 saved queries, the most there can be is 100"
        )
        assert over_by_panel.status_code == 400
        assert over_by_tool["error"] in _words(over_by_panel.text)
        assert over_by_tool["hint"] in _words(over_by_panel.text)
        assert (
            await db[f"{SERVICE_COLLECTION}_saved_queries"].count_documents({})
            == 100
        )
        assert notice_of(over_by_panel.text) == (
            f"{over_by_tool['error']}. {over_by_tool['hint']}"
        )
        names = {
            row["name"]
            async for row in db[f"{SERVICE_COLLECTION}_saved_queries"].find({})
        }
        assert not names & {"bad", "one_more"}


def _retain(database: str, product: str) -> str:
    result = CliRunner().invoke(
        cli,
        [
            product,
            "--connection-string",
            server_dsn(),
            "--database",
            database,
            "history",
            "retain",
            "--ttl",
            "P90D",
            "--dry-run",
        ],
    )
    assert result.exit_code == 0, result.output
    return result.output


async def test_mcp_65_a_change_by_the_tools_and_one_on_the_panel_leave_the_same_kind_of_history() -> (
    None
):
    mcp_config = McpConfig(
        mode=Mode.FULL,
        run=RunMode.SERVER,
        history=True,
        collections={
            "orders": CollectionRules(history_ttl=dt.timedelta(days=30))
        },
    )
    panel_config = AdminConfig(
        run=RunMode.SERVER,
        mode=Mode.FULL,
        secret=SERVER_SECRET,
        secure_cookies=False,
        history=True,
        collections={
            "orders": CollectionRules(history_ttl=dt.timedelta(days=30))
        },
    )
    async with scratch_database("mcp_shared_history") as db:
        await init_on(db, Order, skip_indexes=True)
        by_tool = await Order(n=1).insert()
        by_panel = await Order(n=1).insert()
        accounts = Accounts(db)
        await accounts._start(indexes=True)
        await accounts.create_user(
            "root", [ADMINISTRATOR.name], password=PASSWORD
        )
        async with (
            open_admin_client(
                db, config=panel_config, signed_in=False, models=[Order]
            ) as first,
            serving(db, mcp_config, MemoryAudit(), models=[Order]) as (
                url,
                mcp_accounts,
            ),
        ):
            secret, _ = await mcp_accounts.create_token("root", "laptop")
            async with connected(url, secret) as tools:
                changed = await _tool(
                    tools,
                    "change",
                    {
                        "way": "query",
                        "step": "update",
                        "collection": "orders",
                        "filter": {"_id": str(by_tool.id)},
                        "update": {"$set": {"n": 2}},
                    },
                )
                assert changed["ok"] is True, changed
            root = await _visit(first, "root")
            edited = await edit_inline(root, "orders", by_panel.id, {"n": "3"})
            assert edited["status"] == "saved", edited
            shown = await root.get(f"/c/orders/d/{by_tool.id}?view=history")
            assert shown.status_code == 200
            assert shown.status_code == 200
            assert re.search(
                r"History · 1 .* done root update via mcp \(token laptop\) n changed\s*$",
                _words(shown.text),
            )
            shown = await root.get(f"/c/orders/d/{by_panel.id}?view=history")
            assert shown.status_code == 200
            assert re.search(
                r"History · 1 .* done root change via panel n changed\s*$",
                _words(shown.text),
            )

        rows = {
            row["via"]: row
            async for row in db[journal_collection(SERVICE_COLLECTION)].find(
                {"security": False, "collection": "orders"}
            )
        }
        assert sorted(rows) == ["mcp", "panel"]
        for row in rows.values():
            assert row["status"] == "done"
            assert row["affected"] == 1
            assert row["expires_at"] - row["at"] == dt.timedelta(days=30)
            assert row["detail"]["changes"] == {"n": {"changed": True}}
        assert rows["mcp"]["doc_ids"] == [by_tool.id]
        assert rows["panel"]["doc_ids"] == [by_panel.id]

        # both products count the same history the same way
        by_mcp = await asyncio.to_thread(_retain, db.name, "mcp")
        by_admin = await asyncio.to_thread(_retain, db.name, "admin")
        assert by_mcp == by_admin
        assert "would be stamped" in by_mcp
