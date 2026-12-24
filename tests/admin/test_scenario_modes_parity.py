"""The same model and the same journey in the local, the shared and the embedded panel: the same answers."""

from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from html import unescape
from typing import Any
from urllib.parse import quote

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie.auth import ADMINISTRATOR
from beanie.platform.access import RunMode
from beanie.platform.access._accounts import Accounts
from beanie.platform.admin import AdminConfig
from tests.support.admin import (
    SERVER_SECRET,
    AdminClient,
    csrf_from_html,
    open_admin_client,
    open_embedded_client,
)
from tests.support.admin_flow import (
    TOKEN,
    add_document,
    edit_inline,
    inline_edit,
    sign_in,
)
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.scenario

PASSWORD = "a long password"
SERVER = AdminConfig(
    run=RunMode.SERVER, secret=SERVER_SECRET, secure_cookies=False
)
LIST = [
    ("item", "lamp"),
    ("qty", "3"),
    ("item", "chair"),
    ("qty", "8"),
    ("item", "steam"),
    ("qty", "20"),
]


SEEDED = [("chair", 8), ("lamp", 3), ("steam", 20)]


class Order(Document):
    item: str
    qty: int

    class Settings:
        name = "mp_orders"
        use_state_management = True


def cells(page: str) -> list[tuple[str, str]]:
    """The editable values a page shows, in the order it shows them."""
    return [
        (name, unescape(old))
        for name, old in re.findall(
            r'data-field="([^"]+)" data-old="([^"]*)"', page
        )
    ]


def answers(page: str) -> list[str]:
    """The values of the rows a query answered, in order."""
    return [
        unescape(value)
        for value in re.findall(
            r'<span class="cell-(?:string|int)[^"]*" title="([^"]*)"', page
        )
    ]


async def _rows(db: AsyncDatabase[Any]) -> list[tuple[str, int]]:
    rows = [(row["item"], row["qty"]) async for row in db["mp_orders"].find()]
    return sorted(rows)


async def journey(
    client: AdminClient, db: AsyncDatabase[Any]
) -> dict[str, Any]:
    """What a person does with one model, and what each step answered."""
    seen: dict[str, Any] = {}

    async def look(label: str, path: str) -> str:
        answer = await client.get(path)
        seen[label + " status"] = answer.status_code
        return answer.text

    table = "/c/mp_orders?view=table"
    seen["listed"] = cells(await look("list", table))
    seen["json"] = cells(await look("json", "/c/mp_orders?view=json"))
    seen["filtered"] = cells(await look("filter", table + "&f=qty|above|5"))
    seen["sorted"] = cells(await look("sort", table + "&sort=-qty"))
    seen["searched"] = cells(
        await look("search", table + "&f=item|contains|am")
    )
    added = await add_document(
        client, "mp_orders", '{"item": "vase", "qty": 9}'
    )
    seen["added"] = (added.status_code, await _rows(db))
    row = await db["mp_orders"].find_one({"item": "vase"})
    assert row is not None
    edited = await edit_inline(client, "mp_orders", row["_id"], {"qty": "11"})
    seen["edited"] = (edited["status"], await _rows(db))
    refused = await edit_inline(
        client, "mp_orders", row["_id"], {"qty": "many"}
    )
    seen["invalid"] = (refused["status"], await _rows(db))
    inline = await inline_edit(
        client, "mp_orders", row["_id"], "qty", "11", "12"
    )
    seen["inline"] = (inline["status"], await _rows(db))
    exported = await client.get("/c/mp_orders/export?format=json")
    seen["export"] = (
        exported.status_code,
        sorted((d["item"], d["qty"]) for d in json.loads(exported.text)),
    )
    query = {
        "collection": "mp_orders",
        "pipeline": [{"$match": {"qty": {"$gt": 5}}}, {"$sort": {"qty": 1}}],
    }
    ran = await client.get(
        "/c/mp_orders/query", params={"q": json.dumps(query), "view": "table"}
    )
    seen["query"] = (ran.status_code, answers(ran.text))
    steps = "s=" + quote("group|item|n=count") + "&s=" + quote("sort|item|asc")
    grouped = await look("analysis", f"/c/mp_orders/analysis?{steps}")
    seen["grouped"] = re.findall(
        r'<td class="cell[^"]*"[^>]*>\s*([^<]*?)\s*</td>', grouped
    )
    return seen


@asynccontextmanager
async def _local(db: AsyncDatabase[Any]) -> AsyncIterator[AdminClient]:
    async with open_admin_client(db, models=[Order]) as client:
        client.headers.update(TOKEN)
        yield client


@asynccontextmanager
async def _server(db: AsyncDatabase[Any]) -> AsyncIterator[AdminClient]:
    accounts = Accounts(db)
    await accounts._start(indexes=True)
    await accounts.create_user("root", [ADMINISTRATOR.name], password=PASSWORD)
    async with open_admin_client(
        db, SERVER, signed_in=False, models=[Order]
    ) as client:
        await sign_in(client, "root", PASSWORD, SERVER_SECRET)
        yield client


@asynccontextmanager
async def _embedded(db: AsyncDatabase[Any]) -> AsyncIterator[AdminClient]:
    async with open_embedded_client(db, models=[Order]) as client:
        client.headers["x-csrf-token"] = csrf_from_html(
            (await client.get("/")).text
        )
        yield client


MODES: dict[str, Callable[[AsyncDatabase[Any]], Any]] = {
    "local": _local,
    "server": _server,
    "embedded": _embedded,
}


async def test_adm_79_the_same_journey_gives_the_same_answers_in_every_mode() -> (
    None
):
    transcripts: dict[str, dict[str, Any]] = {}
    for mode, start in MODES.items():
        async with scratch_database("modes") as db:
            await init_on(db, Order, skip_indexes=True)
            await Order.insert_many(
                [
                    Order(item="lamp", qty=3),
                    Order(item="chair", qty=8),
                    Order(item="steam", qty=20),
                ]
            )
            async with start(db) as client:
                transcripts[mode] = await journey(client, db)
    local = transcripts["local"]
    assert local["listed"] == LIST
    assert local["json"] == LIST
    assert local["filtered"] == LIST[2:]
    assert local["sorted"] == [
        LIST[4],
        LIST[5],
        LIST[2],
        LIST[3],
        LIST[0],
        LIST[1],
    ]
    assert local["searched"] == [LIST[0], LIST[1], LIST[4], LIST[5]]
    assert local["added"] == (303, [*SEEDED, ("vase", 9)])
    assert local["edited"] == ("saved", [*SEEDED, ("vase", 11)])
    assert local["invalid"] == ("error", [*SEEDED, ("vase", 11)])
    assert local["inline"] == ("saved", [*SEEDED, ("vase", 12)])
    assert local["export"] == (200, [*SEEDED, ("vase", 12)])
    assert local["query"] == (200, ["chair", "8", "vase", "12", "steam", "20"])
    assert local["grouped"] == [
        "chair",
        "1",
        "lamp",
        "1",
        "steam",
        "1",
        "vase",
        "1",
    ]
    assert transcripts["server"] == local
    assert transcripts["embedded"] == local
