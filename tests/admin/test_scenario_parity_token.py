"""A narrowed token on the embedded panel and on the MCP server: one narrowing, one policy."""

from __future__ import annotations

import html
import json
import re
from typing import Any

import httpx2
import pytest
from asgi_lifespan import LifespanManager

from beanie import Document
from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Prefix
from beanie.auth import (
    Auth,
    Bearer,
    Identifier,
    Identifiers,
    MFARealm,
    RightsSettings,
    Token,
    TokenSettings,
    User,
)
from beanie.platform.access import AccessRole, Collections, RunMode
from beanie.platform.access._accounts import Accounts
from beanie.platform.access._audit import MemoryAudit
from beanie.platform.admin import AdminConfig, create_admin_app
from beanie.platform.admin.embedded import resolver_from_auth
from beanie.platform.mcp import McpConfig
from tests.support.admin import EMBEDDED_SECRET
from tests.support.database import init_on, scratch_database
from tests.support.mcp import connected, serving

pytestmark = [pytest.mark.scenario, pytest.mark.e2e]

PASSWORD = "a long enough password"
SECRET_AMOUNT = 777123


class ShopUser(User):
    pass


class ShopIdentifier(Identifier):
    pass


class ShopToken(Token):
    pass


class Order(Document):
    n: int = 0

    class Settings:
        name = "Order"
        use_soft_delete = True


class OrderLine(Document):
    n: int = 0

    class Settings:
        name = "OrderLine"


class Payment(Document):
    amount: int = 0

    class Settings:
        name = "payments"


CLERK = AccessRole(
    name="clerk",
    mode=Mode.FULL,
    collections=Collections.ALL,
    rights=frozenset(
        {
            Right.READ,
            Right.QUERY,
            Right.EDIT,
            Right.CREATE,
            Right.DELETE,
            Right.EXPORT,
        }
    ),
)
READING = {Right.READ, Right.QUERY}
WRITING = {Right.READ, Right.QUERY, Right.EDIT, Right.CREATE, Right.DELETE}
POLICY: dict[str, Any] = {
    "default_limit": 5,
    "max_limit": 10,
    "allow_hard_delete": False,
    "exclude_names": ("payments",),
}


async def _tool(session: Any, tool: str, arguments: dict[str, Any]) -> Any:
    result = await session.call_tool(tool, arguments)
    return json.loads(result.content[0].text)


def _words(page: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html.unescape(page)))


def _lookup(target: str) -> dict[str, Any]:
    return {
        "collection": "Order",
        "pipeline": [{"$lookup": {"from": target, "pipeline": [], "as": "x"}}],
    }


async def test_adm_76_a_narrowed_token_has_the_same_reach_on_the_panel_and_in_the_tools() -> (
    None
):
    async with scratch_database("scenario_token_parity") as db:
        await init_on(
            db,
            ShopUser,
            ShopIdentifier,
            ShopToken,
            Order,
            OrderLine,
            Payment,
            skip_indexes=True,
        )
        for number in range(15):
            await Order(n=number).insert()
        await Payment(amount=SECRET_AMOUNT).insert()
        await db["ledger"].insert_one({"amount": SECRET_AMOUNT})

        # the panel of a site knows its people by the Auth of the site, the
        # tools by the accounts of the server: one person, one narrowing each
        site = Auth(
            user_model=ShopUser,
            identifier_model=ShopIdentifier,
            token_model=ShopToken,
            identifiers=[Identifiers.email()],
            rights=RightsSettings(roles=(CLERK,)),
            tokens=TokenSettings(policies={"api": Bearer()}),
            mfa=MFARealm.disabled(),
        )
        person = await site.register(
            identifiers={"email": "ann@example.com"},
            password=PASSWORD,
            roles=["clerk"],
        )
        accounts = Accounts(db)
        await accounts._start(indexes=True)
        await accounts.create_role(CLERK)
        await accounts.create_user("ann", [CLERK.name], password=PASSWORD)
        reach = [Prefix("Order")]
        on_panel = {
            "narrow": await site.create_token(
                person,
                policy="api",
                mode=Mode.READ_ONLY,
                rights=READING,
                collections=reach,
            ),
            "wide": await site.create_token(
                person,
                policy="api",
                mode=Mode.FULL,
                rights=WRITING,
                collections=reach,
            ),
        }
        in_tools = {
            "narrow": (
                await accounts.create_token(
                    "ann",
                    "narrow",
                    mode=Mode.READ_ONLY,
                    rights=READING,
                    collections=reach,
                )
            )[0],
            "wide": (
                await accounts.create_token(
                    "ann",
                    "wide",
                    mode=Mode.FULL,
                    rights=WRITING,
                    collections=reach,
                )
            )[0],
        }
        app = create_admin_app(
            AdminConfig(
                run=RunMode.EMBEDDED,
                secret=EMBEDDED_SECRET,
                mode=Mode.FULL,
                **POLICY,
            ),
            database=db,
            auth=resolver_from_auth(site),
            models=[Order, OrderLine, Payment],
        )
        async with (
            LifespanManager(app),
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app),
                base_url="http://testserver",
            ) as panel,
            serving(
                db,
                McpConfig(mode=Mode.FULL, run=RunMode.SERVER, **POLICY),
                MemoryAudit(),
                models=[Order, OrderLine, Payment],
            ) as (url, _),
            connected(url, in_tools["narrow"]) as narrow,
            connected(url, in_tools["wide"]) as wide,
        ):
            as_narrow = {"authorization": f"Bearer {on_panel['narrow']}"}
            as_wide = {"authorization": f"Bearer {on_panel['wide']}"}

            # the same two collections: the others are not there
            home = await panel.get("/", headers=as_narrow)
            described = await _tool(narrow, "describe", {})
            assert set(re.findall(r'href="/c/([^"/?]+)', home.text)) == {
                "Order",
                "OrderLine",
            }
            assert [c["name"] for c in described["collections"]] == [
                "Order",
                "OrderLine",
            ]
            assert [sorted(c["can"]) for c in described["collections"]] == [
                ["aggregate", "read"]
            ] * 2
            assert (
                await panel.get("/c/payments", headers=as_narrow)
            ).status_code == 404

            # a page asked for more than the policy gives is cut at its maximum
            listing = await panel.get("/c/Order?limit=50", headers=as_narrow)
            shown = set(re.findall(r"/c/Order/d/([0-9a-f]{24})", listing.text))
            assert len(shown) == 10
            assert "1\u201310" in html.unescape(listing.text)
            read = await _tool(
                narrow,
                "query",
                {"collection": "Order", "pipeline": [], "limit": 50},
            )
            assert read["ok"] is True
            assert len(read["documents"]) == 10
            assert read["notes"] == [
                "limit 50 was reduced to the maximum of 10"
            ]

            # a join into a collection the token does not reach is refused as
            # a collection that is not there, and reads nothing of it
            for target in ("payments", "ledger"):
                absent = "nothing"
                by_panel = {
                    name: await panel.get(
                        "/query",
                        params={"q": json.dumps(_lookup(name)), "mode": "run"},
                        headers=as_narrow,
                    )
                    for name in (target, absent)
                }
                by_tool = {
                    name: await _tool(narrow, "query", _lookup(name))
                    for name in (target, absent)
                }
                shut, missing = by_panel[target], by_panel[absent]
                assert shut.status_code == missing.status_code == 400
                assert _words(shut.text).replace(target, "X") == _words(
                    missing.text
                ).replace(absent, "X")
                assert "there is no collection" in _words(shut.text)
                refused, gone = by_tool[target], by_tool[absent]
                assert refused["ok"] is gone["ok"] is False
                assert refused["error"].replace(target, "X") == gone[
                    "error"
                ].replace(absent, "X")
                assert refused["hint"] == gone["hint"]
                assert (
                    refused["error"]
                    == f"the collection '{target}' is not available under this policy"
                )
                assert str(SECRET_AMOUNT) not in shut.text + json.dumps(
                    refused
                )

            # a read-only token writes nothing: the panel refuses, the tool is not offered
            before = await db["Order"].count_documents({})
            tools_offered = [t.name for t in (await narrow.list_tools()).tools]
            assert tools_offered == ["describe", "query", "saved"]
            unknown = await _tool(
                narrow,
                "change",
                {
                    "way": "object",
                    "step": "insert",
                    "collection": "Order",
                    "documents": [{"n": 99}],
                },
            )
            assert unknown["ok"] is False
            assert unknown["error"] == "there is no tool 'change'"
            marked = await db["Order"].find_one({})
            assert marked is not None
            for path, form in (
                (
                    "/c/Order/new/save",
                    {"mode": "json", "document": '{"n": 99}'},
                ),
                (
                    f"/c/Order/d/{marked['_id']}/delete",
                    {"hard": "0", "confirm_word": ""},
                ),
            ):
                refused_write = await panel.post(
                    path, data=form, headers=as_narrow
                )
                assert refused_write.status_code == 403, path
            assert await db["Order"].count_documents({}) == before
            assert (
                await db["Order"].count_documents({"_deleted_at": None})
                == before
            )

            # a token that may delete still meets the policy: no hard delete on either
            hard_by_panel = await panel.post(
                f"/c/Order/d/{marked['_id']}/delete",
                data={"hard": "1", "confirm_word": "delete"},
                headers=as_wide,
            )
            hard_by_tool = await _tool(
                wide,
                "change",
                {
                    "way": "object",
                    "step": "delete",
                    "collection": "Order",
                    "filter": {"_id": str(marked["_id"])},
                    "hard": True,
                },
            )
            assert hard_by_panel.status_code == 400
            assert hard_by_tool["ok"] is False
            assert hard_by_tool["error"] in _words(hard_by_panel.text)
            assert hard_by_tool["hint"] in _words(hard_by_panel.text)
            assert await db["Order"].count_documents({}) == before
