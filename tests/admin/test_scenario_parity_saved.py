"""Saved queries on the panel and in the tools of MCP: one store, one rule for who sees, overwrites and deletes."""

from __future__ import annotations

import html
import itertools
import json
import re
from typing import Any

import pytest

from beanie import Document
from beanie._modes import Mode
from beanie._rights_patterns import Name
from beanie.auth import ADMINISTRATOR
from beanie.platform.access import AccessRole, Collections, RunMode
from beanie.platform.access._accounts import Accounts
from beanie.platform.access._audit import MemoryAudit
from beanie.platform.access._presets import preset
from beanie.platform.access._saved_queries import ServiceBacking
from beanie.platform.admin import AdminConfig
from beanie.platform.explore._store import QueryStore
from beanie.platform.mcp import McpConfig
from tests.support.admin import SERVER_SECRET, AdminClient, open_admin_client
from tests.support.admin_flow import (
    another_browser,
    notice_of,
    sign_in,
    token_of,
)
from tests.support.database import init_on, scratch_database
from tests.support.mcp import connected, serving

pytestmark = [pytest.mark.scenario, pytest.mark.e2e]

PASSWORD = "a long password"


class Order(Document):
    n: int = 0
    customer: int = 0

    class Settings:
        name = "orders"


class Customer(Document):
    number: int
    name: str = ""

    class Settings:
        name = "customers"


PLAIN = {"collection": "orders", "pipeline": [{"$match": {"n": 1}}]}
OF_CUSTOMERS = {
    "collection": "customers",
    "pipeline": [{"$match": {"name": "Ann"}}],
}
JOINED = {
    "collection": "orders",
    "pipeline": [
        {
            "$lookup": {
                "from": "customers",
                "localField": "customer",
                "foreignField": "number",
                "as": "who",
            }
        }
    ],
}


async def _tool(session: Any, tool: str, arguments: dict[str, Any]) -> Any:
    result = await session.call_tool(tool, arguments)
    return json.loads(result.content[0].text)


def _words(page: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html.unescape(page)))


def _panel_names(page: str) -> set[str]:
    return set(re.findall(r'use=([^"&]+)', page))


async def test_adm_75_the_panel_and_the_tools_list_open_overwrite_and_delete_saved_queries_alike() -> (
    None
):
    ticks = itertools.count(0, 10)
    async with scratch_database("scenario_saved_parity") as db:
        await init_on(db, Order, Customer, skip_indexes=True)
        await Order(n=1, customer=1).insert()
        await Customer(number=1, name="Ann").insert()
        accounts = Accounts(db)
        await accounts._start(indexes=True)
        wide = preset("viewer").role("wide")
        narrow = AccessRole(
            name="narrow",
            mode=Mode.READ_ONLY,
            collections=Collections.ALL,
            exclude=(Name("customers"),),
            rights=wide.rights,
        )
        await accounts.create_role(wide)
        await accounts.create_role(narrow)
        await accounts.create_user(
            "root", [ADMINISTRATOR.name], password=PASSWORD
        )
        await accounts.create_user("ann", [wide.name], password=PASSWORD)
        panel_config = AdminConfig(
            run=RunMode.SERVER, secret=SERVER_SECRET, secure_cookies=False
        )
        mcp_config = McpConfig(mode=Mode.READ_ONLY, run=RunMode.SERVER)
        # the store of the tools reads the database at every call: the clock
        # of the test moves ten seconds on each look at it
        store = QueryStore(
            backing=ServiceBacking(db, mcp_config.service_collection),
            clock=lambda: float(next(ticks)),
        )
        async with (
            open_admin_client(
                db,
                config=panel_config,
                signed_in=False,
                models=[Order, Customer],
            ) as ann,
            serving(
                db,
                mcp_config,
                MemoryAudit(),
                models=[Order, Customer],
                store=store,
            ) as (url, mcp_accounts),
        ):
            await sign_in(ann, "ann", PASSWORD, SERVER_SECRET)
            root = another_browser(ann)
            try:
                await sign_in(root, "root", PASSWORD, SERVER_SECRET)

                async def keep(
                    client: AdminClient, name: str, query: dict[str, Any]
                ) -> Any:
                    return await client.post(
                        f"/c/{query['collection']}/query/save",
                        data={"q": json.dumps(query), "name": name},
                        headers=token_of(client),
                    )

                # ann may open both collections: she keeps a query on each and a join
                for name, query in (
                    ("q_orders", PLAIN),
                    ("q_customers", OF_CUSTOMERS),
                    ("q_joined", JOINED),
                ):
                    assert (await keep(ann, name, query)).status_code == 303
                assert (
                    await keep(root, "r_customers", OF_CUSTOMERS)
                ).status_code == 303

                # then customers is closed to her
                await accounts.set_roles("ann", [narrow.name])
                ann_secret = (
                    await mcp_accounts.create_token("ann", "laptop")
                )[0]
                root_secret = (
                    await mcp_accounts.create_token("root", "laptop")
                )[0]
                await ann.app.state.admin.saved_changed()
                async with (
                    connected(url, ann_secret) as ann_tools,
                    connected(url, root_secret) as root_tools,
                ):
                    # list: ann sees the one she can still open, the administrator sees all
                    for tools, client, names in (
                        (ann_tools, ann, {"q_orders"}),
                        (
                            root_tools,
                            root,
                            {
                                "q_orders",
                                "q_customers",
                                "q_joined",
                                "r_customers",
                            },
                        ),
                    ):
                        listed = await _tool(
                            tools, "saved", {"action": "list"}
                        )
                        assert {q["name"] for q in listed["queries"]} == names
                        assert (
                            _panel_names((await client.get("/query")).text)
                            == names
                        )
                    by_root = {
                        q["name"]: (q["collection"], q["owner"])
                        for q in (
                            await _tool(
                                root_tools, "saved", {"action": "list"}
                            )
                        )["queries"]
                    }
                    assert by_root == {
                        "q_orders": ("orders", "ann"),
                        "q_customers": ("customers", "ann"),
                        "q_joined": ("orders", "ann"),
                        "r_customers": ("customers", "root"),
                    }

                    # open and run: a query on a closed collection or a join into it is not there for ann
                    for name in ("q_customers", "q_joined", "r_customers"):
                        by_tool = await _tool(
                            ann_tools, "query", {"saved": name}
                        )
                        by_panel = await ann.get(f"/c/orders/query?use={name}")
                        assert by_tool["ok"] is False
                        assert by_tool["error"].startswith(
                            f"no saved query '{name}'"
                        )
                        assert by_tool["hint"] == "Saved queries: q_orders."
                        said = notice_of(by_panel.text)
                        assert by_tool["error"] in said
                        assert by_tool["hint"] in said
                        assert "$lookup" not in html.unescape(by_panel.text)
                    ran = await _tool(
                        ann_tools, "query", {"saved": "q_orders"}
                    )
                    assert ran["ok"] is True
                    assert [d["n"] for d in ran["documents"]] == [1]
                    opened = await ann.get("/c/orders/query?use=q_orders")
                    assert '"$match"' in html.unescape(opened.text)
                    assert "1 rows" in _words(opened.text)

                    # the administrator opens and runs the join on both
                    joined = await _tool(
                        root_tools, "query", {"saved": "q_joined"}
                    )
                    assert joined["ok"] is True, joined
                    assert [
                        d["who"][0]["name"] for d in joined["documents"]
                    ] == ["Ann"]
                    on_panel = await root.get("/c/orders/query?use=q_joined")
                    assert '"$lookup"' in html.unescape(on_panel.text)
                    assert "1 rows" in _words(on_panel.text)

                    # overwrite: a name she holds on a closed collection is refused by both, the query stays
                    for name in ("q_customers", "q_joined"):
                        by_tool = await _tool(
                            ann_tools,
                            "saved",
                            {"action": "save", "name": name, **PLAIN},
                        )
                        by_panel = await keep(ann, name, PLAIN)
                        assert by_tool == {
                            "ok": False,
                            "error": f"the name '{name}' cannot be used",
                            "hint": "Choose another name for the saved query.",
                        }
                        assert by_panel.status_code == 400
                        said = notice_of(by_panel.text)
                        assert by_tool["error"] in said
                        assert by_tool["hint"] in said
                    # a name on a collection she may open is replaced by both (the last write wins)
                    again = {
                        "collection": "orders",
                        "pipeline": [{"$match": {"n": 2}}],
                    }
                    assert (
                        await _tool(
                            ann_tools,
                            "saved",
                            {"action": "save", "name": "q_orders", **again},
                        )
                    )["ok"] is True
                    row = await db["_beanie_admin_saved_queries"].find_one(
                        {"name": "q_orders", "owner_name": "ann"}
                    )
                    assert row is not None
                    assert json.loads(row["query_json"]) == again
                    assert (
                        await keep(ann, "q_orders", PLAIN)
                    ).status_code == 303
                    row = await db["_beanie_admin_saved_queries"].find_one(
                        {"name": "q_orders", "owner_name": "ann"}
                    )
                    assert row is not None
                    assert json.loads(row["query_json"]) == PLAIN

                    # delete: she cannot delete what she cannot see, on either surface
                    for name in ("q_customers", "q_joined", "r_customers"):
                        by_tool = await _tool(
                            ann_tools,
                            "saved",
                            {"action": "delete", "name": name},
                        )
                        by_panel = await ann.post(
                            "/c/orders/query/delete",
                            data={"name": name},
                            headers=token_of(ann),
                        )
                        assert by_tool["ok"] is False
                        assert by_panel.status_code == 400
                        said = notice_of(by_panel.text)
                        assert by_tool["error"] in said
                        assert by_tool["hint"] in said
                    # the administrator deletes one by each surface
                    by_tool = await _tool(
                        root_tools,
                        "saved",
                        {"action": "delete", "name": "q_joined"},
                    )
                    assert by_tool["ok"] is True, by_tool
                    await ann.app.state.admin.saved_changed()
                    by_panel = await root.post(
                        "/c/orders/query/delete",
                        data={"name": "q_customers"},
                        headers=token_of(root),
                    )
                    assert by_panel.status_code == 303, notice_of(
                        by_panel.text
                    )
                    left = {
                        q["name"]
                        for q in (
                            await _tool(
                                root_tools, "saved", {"action": "list"}
                            )
                        )["queries"]
                    }
                    assert left == {"q_orders", "r_customers"}
            finally:
                await root.aclose()
