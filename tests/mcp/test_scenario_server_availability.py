"""End-to-end scenarios of a server-mode MCP process: a token goes, the database goes, the service refuses."""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import time
from typing import Any

import httpx2
import pytest
from pymongo import AsyncMongoClient

from beanie import Document
from beanie._modes import Mode
from beanie.platform.access import RunMode
from beanie.platform.access._accounts import SERVICE_COLLECTION
from beanie.platform.access._audit import MemoryAudit
from beanie.platform.access._presets import preset
from beanie.platform.access._saved_queries import ServiceBacking
from beanie.platform.explore._store import QueryStore
from beanie.platform.mcp import McpConfig
from tests.support.database import init_on, scratch_database, server_dsn
from tests.support.failpoint import failpoint, unique_app_name
from tests.support.mcp import assert_refused, connected, serving

pytestmark = [pytest.mark.scenario, pytest.mark.e2e]

CONFIG = McpConfig(mode=Mode.NO_DELETE, run=RunMode.SERVER)
STREAM = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
}
SLOW_QUERY = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "tools/call",
    "params": {
        "name": "query",
        "arguments": {"collection": "orders", "pipeline": []},
    },
}


class Order(Document):
    status: str = ""

    class Settings:
        name = "orders"


async def test_mcp_53_a_revoked_or_expired_token_loses_its_open_stream_and_its_next_request() -> (
    None
):
    mongo: AsyncMongoClient[Any] = AsyncMongoClient(
        server_dsn(), appName=unique_app_name()
    )
    try:
        async with scratch_database("mcp_revoked_stream") as db:
            flaky = mongo[db.name]
            await init_on(flaky, Order, skip_indexes=True)
            await flaky["orders"].insert_one({"status": "open"})
            async with serving(
                flaky, CONFIG, MemoryAudit(), models=[Order], cache_seconds=0.1
            ) as (url, accounts):
                editor = preset("editor").role("editor")
                await accounts.create_role(editor)
                await accounts.create_user("ann", [editor.name])
                await accounts.create_user("bob", [editor.name])
                ann, _ = await accounts.create_token(
                    "ann", "laptop", mode=Mode.NO_DELETE
                )
                bob, _ = await accounts.create_token(
                    "bob", "laptop", mode=Mode.NO_DELETE
                )
                soon, _ = await accounts.create_token(
                    "ann",
                    "short",
                    mode=Mode.NO_DELETE,
                    expires=dt.date.today() + dt.timedelta(days=1),
                )
                async with httpx2.AsyncClient(timeout=30) as client:
                    opened_headers: dict[str, str] = {}

                    async def open_stream(
                        token: str, *, record: bool = False
                    ) -> None:
                        async with client.stream(
                            "POST",
                            url,
                            json=SLOW_QUERY,
                            headers={
                                **STREAM,
                                "Authorization": f"Bearer {token}",
                            },
                        ) as response:
                            if record:
                                opened_headers["status"] = str(
                                    response.status_code
                                )
                                opened_headers["content-type"] = (
                                    response.headers.get("content-type", "")
                                )
                            async for _ in response.aiter_raw():
                                pass

                    async with failpoint(
                        mongo,
                        data={
                            "failCommands": ["explain"],
                            "blockConnection": True,
                            "blockTimeMS": 10_000,
                        },
                    ):
                        watching = asyncio.create_task(
                            open_stream(ann, record=True)
                        )
                        watching_other = asyncio.create_task(open_stream(bob))
                        try:
                            await asyncio.sleep(0.5)
                            assert opened_headers.get("status") == "200"
                            assert opened_headers.get(
                                "content-type", ""
                            ).startswith("text/event-stream")
                            assert not watching.done()
                            assert not watching_other.done()
                            await accounts.revoke_token("ann", "laptop")
                            started = time.monotonic()
                            await asyncio.wait_for(watching, 5)
                            # the stream ended within a few cache windows, not a minute
                            assert time.monotonic() - started < 3
                            # the stream of the other person is still open
                            assert not watching_other.done()
                        finally:
                            watching.cancel()
                            watching_other.cancel()
                            await asyncio.gather(
                                watching,
                                watching_other,
                                return_exceptions=True,
                            )

                    # the next request of the revoked token is refused
                    refused = await client.post(
                        url,
                        json=SLOW_QUERY,
                        headers={**STREAM, "Authorization": f"Bearer {ann}"},
                    )
                    assert refused.status_code == 401
                    assert refused.headers["www-authenticate"] == "Bearer"
                    assert refused.text == "unauthorized"

                    # an expired token: the stored expiry is moved into the past
                    moved = await db[
                        f"{SERVICE_COLLECTION}_tokens"
                    ].update_many(
                        {"name": "short"},
                        {
                            "$set": {
                                "expires_at": dt.datetime.now(dt.UTC).replace(
                                    tzinfo=None
                                )
                                - dt.timedelta(days=1)
                            }
                        },
                    )
                    assert moved.modified_count == 1
                    await asyncio.sleep(0.3)
                    expired = await client.post(
                        url,
                        json=SLOW_QUERY,
                        headers={**STREAM, "Authorization": f"Bearer {soon}"},
                    )
                    assert expired.status_code == 401
                    assert expired.headers["www-authenticate"] == "Bearer"

                    # the server was never restarted: another token still works
                    async with connected(url, bob) as session:
                        listing = await session.call_tool("describe", {})
                        assert json.loads(listing.content[0].text)["ok"] is True
    finally:
        await mongo.close()


async def test_mcp_60_the_probes_say_alive_while_the_database_is_down_and_ready_says_unavailable() -> (
    None
):
    mongo: AsyncMongoClient[Any] = AsyncMongoClient(
        server_dsn(), appName=unique_app_name()
    )
    try:
        async with scratch_database("mcp_probes_outage") as db:
            flaky = mongo[db.name]
            async with (
                serving(flaky, CONFIG, MemoryAudit(), probes=True) as (url, _),
                httpx2.AsyncClient(timeout=30) as client,
            ):
                base = url.removesuffix("/mcp")
                for path in ("/health", "/ready"):
                    healthy = await client.get(base + path)
                    assert healthy.status_code == 200
                    assert healthy.json() == {"status": "ok"}

                # the database answers with an error: ready says unavailable at once
                async with failpoint(
                    mongo, data={"failCommands": ["ping"], "errorCode": 13}
                ):
                    health = await client.get(base + "/health")
                    ready = await client.get(base + "/ready")
                assert (health.status_code, health.json()) == (
                    200,
                    {"status": "ok"},
                )
                assert (ready.status_code, ready.json()) == (
                    503,
                    {"status": "unavailable"},
                )

                # the database does not answer at all: ready gives up after about 2 s
                async with failpoint(
                    mongo,
                    data={
                        "failCommands": ["ping"],
                        "blockConnection": True,
                        "blockTimeMS": 15_000,
                    },
                ):
                    started = time.monotonic()
                    health = await client.get(base + "/health")
                    health_seconds = time.monotonic() - started
                    ready = await client.get(base + "/ready")
                    ready_seconds = time.monotonic() - started - health_seconds
                assert (health.status_code, health.json()) == (
                    200,
                    {"status": "ok"},
                )
                assert health_seconds < 1
                assert (ready.status_code, ready.json()) == (
                    503,
                    {"status": "unavailable"},
                )
                assert 1.5 < ready_seconds < 4

                # the database is back
                again = await client.get(base + "/ready")
                assert again.status_code == 200
    finally:
        await mongo.close()


async def test_mcp_61_a_service_collection_that_refuses_stops_save_and_delete_but_list_keeps_the_known_queries(
    caplog: pytest.LogCaptureFixture,
) -> None:
    mongo: AsyncMongoClient[Any] = AsyncMongoClient(
        server_dsn(), appName=unique_app_name()
    )
    try:
        async with scratch_database("mcp_saved_outage") as db:
            await init_on(db, Order, skip_indexes=True)
            flaky = mongo[db.name]
            store = QueryStore(
                backing=ServiceBacking(flaky, CONFIG.service_collection)
            )
            async with serving(
                db, CONFIG, MemoryAudit(), models=[Order], store=store
            ) as (url, accounts):
                editor = preset("editor").role("editor")
                await accounts.create_role(editor)
                await accounts.create_user("ann", [editor.name])
                secret, _ = await accounts.create_token(
                    "ann", "laptop", mode=Mode.NO_DELETE
                )

                async def saved(
                    session: Any, arguments: dict[str, Any]
                ) -> dict[str, Any]:
                    result = await session.call_tool("saved", arguments)
                    answer: dict[str, Any] = json.loads(result.content[0].text)
                    return answer

                new_query = {
                    "action": "save",
                    "name": "new_q",
                    "collection": "orders",
                    "pipeline": [],
                }
                async with connected(url, secret) as session:
                    kept = await saved(
                        session, {**new_query, "name": "existing"}
                    )
                    assert kept == {"ok": True, "saved_as": "existing"}

                    # the collection refuses writes: save and delete fail, nothing changes
                    async with failpoint(
                        mongo,
                        data={
                            "failCommands": [
                                "update",
                                "findAndModify",
                                "delete",
                            ],
                            "errorCode": 13,
                        },
                    ):
                        refused_save = await saved(session, new_query)
                        refused_delete = await saved(
                            session, {"action": "delete", "name": "existing"}
                        )
                        listed = await saved(session, {"action": "list"})
                    for answer in (refused_save, refused_delete):
                        assert_refused(answer, "could not be")
                        assert answer["hint"].startswith(
                            "The database may be unreachable"
                        )
                    assert [q["name"] for q in listed["queries"]] == [
                        "existing"
                    ]

                    # the collection cannot be read: list answers from what is known
                    # the store of a person looks at the collection again after 2 s
                    await asyncio.sleep(2.2)
                    caplog.clear()
                    with caplog.at_level(logging.WARNING):
                        async with failpoint(
                            mongo,
                            data={"failCommands": ["find"], "errorCode": 13},
                        ):
                            degraded = await saved(session, {"action": "list"})
                            blocked_save = await saved(session, new_query)
                            blocked_delete = await saved(
                                session,
                                {"action": "delete", "name": "existing"},
                            )
                    assert degraded["ok"] is True
                    assert [q["name"] for q in degraded["queries"]] == [
                        "existing"
                    ]
                    for answer in (blocked_save, blocked_delete):
                        assert_refused(answer, "could not be")
                        assert answer["hint"].startswith(
                            "The database may be unreachable"
                        )
                    warnings = [
                        r.getMessage()
                        for r in caplog.records
                        if r.levelno == logging.WARNING
                        and "saved queries could not be read" in r.getMessage()
                    ]
                    assert warnings
                    assert "keeping the known ones" in warnings[0]

                    # the query was neither removed nor replaced meanwhile
                    back = await saved(session, {"action": "list"})
                    assert [q["name"] for q in back["queries"]] == ["existing"]
            stored = [
                row["name"]
                async for row in db[
                    f"{SERVICE_COLLECTION}_saved_queries"
                ].find({})
            ]
            assert stored == ["existing"]
    finally:
        await mongo.close()
