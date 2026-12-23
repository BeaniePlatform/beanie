"""End-to-end scenarios of concurrent clients of one server-mode MCP process, and of a restart of the process."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx2
import pytest

from beanie import Document
from beanie._modes import Mode
from beanie.actions import SaveChanges, before_event
from beanie.platform.access import RunMode
from beanie.platform.access._accounts import SERVICE_COLLECTION
from beanie.platform.access._audit import MemoryAudit
from beanie.platform.access._collection_rules import CollectionRules
from beanie.platform.access._presets import preset
from beanie.platform.access._saved_queries import ServiceBacking
from beanie.platform.explore._store import QueryStore
from beanie.platform.mcp import McpConfig
from tests.support.database import init_on, scratch_database
from tests.support.mcp import connected, serving

pytestmark = [pytest.mark.scenario, pytest.mark.e2e]

CONFIG = McpConfig(
    mode=Mode.NO_DELETE,
    run=RunMode.SERVER,
    collections={"orders": CollectionRules(run_hooks=True)},
)

BARRIERS: list[asyncio.Barrier] = []
"""Where two saves of an `Order` wait for each other, so both have read the row first."""


class Order(Document):
    total: int = 0

    class Settings:
        name = "orders"
        use_revision = True
        use_state_management = True

    @before_event(SaveChanges)
    async def wait_for_the_other_save(self) -> None:
        if BARRIERS:
            await BARRIERS[0].wait()


async def _call(
    session: Any, tool: str, arguments: dict[str, Any]
) -> dict[str, Any]:
    result = await session.call_tool(tool, arguments)
    answer: dict[str, Any] = json.loads(result.content[0].text)
    return answer


def _keep(name: str) -> dict[str, Any]:
    return {
        "action": "save",
        "name": name,
        "collection": "orders",
        "pipeline": [],
    }


async def _setup(accounts: Any) -> tuple[str, str]:
    editor = preset("editor").role("editor")
    await accounts.create_role(editor)
    await accounts.create_user("ann", [editor.name])
    first, _ = await accounts.create_token("ann", "one", mode=Mode.NO_DELETE)
    second, _ = await accounts.create_token("ann", "two", mode=Mode.NO_DELETE)
    return first, second


async def test_mcp_79_two_writers_never_lose_an_update_the_store_stays_exact_and_a_restart_costs_no_session() -> (
    None
):
    async with scratch_database("mcp_concurrent") as db:
        await init_on(db, Order, skip_indexes=True)
        row = await Order(total=1).insert()
        assert row.id is not None

        def store() -> QueryStore:
            return QueryStore(
                backing=ServiceBacking(db, CONFIG.service_collection)
            )

        async with serving(
            db, CONFIG, MemoryAudit(), models=[Order], store=store()
        ) as (url, accounts):
            first, second = await _setup(accounts)
            async with (
                connected(url, first) as one,
                connected(url, second) as two,
            ):
                # 1. both read the row, then both write: one wins, one is told
                BARRIERS.append(asyncio.Barrier(2))
                try:
                    answers = await asyncio.gather(
                        *(
                            _call(
                                session,
                                "change",
                                {
                                    "way": "object",
                                    "step": "change",
                                    "collection": "orders",
                                    "filter": {"_id": str(row.id)},
                                    "set": {"total": total},
                                },
                            )
                            for session, total in ((one, 10), (two, 20))
                        )
                    )
                finally:
                    BARRIERS.clear()
                winners = [a for a in answers if a["ok"]]
                losers = [a for a in answers if not a["ok"]]
                assert len(winners) == 1
                assert winners[0]["affected"] == 1
                assert losers == [
                    {
                        "ok": False,
                        "error": "a document of 'Order' changed after it was "
                        "read, so it was not written",
                        "hint": "Read the document again and repeat the "
                        "change.",
                    }
                ]
                stored = await db["orders"].find_one({"_id": row.id})
                assert stored is not None
                assert stored["total"] == (10 if answers[0]["ok"] else 20)

                # 2. a name that is saved, listed and deleted at the same time
                for round_number in range(5):
                    name = f"q{round_number}"
                    assert (await _call(one, "saved", _keep(name)))["ok"]
                    after = await asyncio.gather(
                        _call(
                            one, "saved", {"action": "delete", "name": name}
                        ),
                        _call(two, "saved", {"action": "list"}),
                        _call(two, "saved", {"action": "list"}),
                        _call(one, "saved", {"action": "list"}),
                    )
                    assert after[0] == {"ok": True, "deleted": name}
                    assert all(a["ok"] for a in after)
                    # a delete that was answered is never undone by a list
                    for _ in range(2):
                        settled = await _call(two, "saved", {"action": "list"})
                        assert name not in [
                            q["name"] for q in settled["queries"]
                        ]
                    assert (
                        await db[
                            f"{SERVICE_COLLECTION}_saved_queries"
                        ].count_documents({"name": name})
                        == 0
                    )

                # the same name saved from two clients at once is one query
                await asyncio.gather(
                    _call(one, "saved", _keep("same")),
                    _call(two, "saved", _keep("same")),
                )
                listed = await _call(one, "saved", {"action": "list"})
                assert [q["name"] for q in listed["queries"]] == ["same"]
                assert (
                    await db[
                        f"{SERVICE_COLLECTION}_saved_queries"
                    ].count_documents({})
                    == 1
                )

        # 3. the process restarts: the same token works, a stale session id is ignored
        async with serving(
            db, CONFIG, MemoryAudit(), models=[Order], store=store()
        ) as (new_url, _):
            async with connected(new_url, first) as again:
                read = await _call(
                    again, "query", {"collection": "orders", "pipeline": []}
                )
                assert read["ok"] is True
                assert [d["total"] for d in read["documents"]] == [
                    stored["total"]
                ]
                kept = await _call(again, "saved", {"action": "list"})
                assert [q["name"] for q in kept["queries"]] == ["same"]
            async with httpx2.AsyncClient(timeout=30) as client:
                stale = await client.post(
                    new_url,
                    headers={
                        "Accept": "application/json, text/event-stream",
                        "Content-Type": "application/json",
                        "Authorization": f"Bearer {first}",
                        "Mcp-Session-Id": "a-session-of-the-old-process",
                    },
                    json={
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "tools/call",
                        "params": {"name": "describe", "arguments": {}},
                    },
                )
                assert stale.status_code == 200
                [data] = [
                    line.removeprefix("data:")
                    for line in stale.text.splitlines()
                    if line.startswith("data:")
                ]
                answer = json.loads(
                    json.loads(data)["result"]["content"][0]["text"]
                )
                assert answer["ok"] is True
                assert [c["name"] for c in answer["collections"]] == ["orders"]
