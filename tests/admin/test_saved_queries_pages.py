"""Feature tests for saved queries in local mode (in memory) and server mode (persisted per owner)."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack
from html import unescape
from typing import Any

import httpx2
import pytest
from pydantic import ConfigDict
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie._rights import Right
from beanie.auth import ADMINISTRATOR
from beanie.platform.access import AccessRole, Collections, RunMode
from beanie.platform.access._accounts import SERVICE_COLLECTION, Accounts
from beanie.platform.access._journal import journal_collection
from beanie.platform.access._presets import preset
from beanie.platform.admin import AdminConfig
from beanie.platform.admin._security import csrf_token
from beanie.platform.admin._sessions import login_csrf
from tests.support.admin import (
    KEY,
    SERVER_SECRET,
    AdminClient,
    csrf_from_html,
    open_admin_client,
    refuse_edit_log_writes,
)
from tests.support.database import init_on
from tests.support.servers import LOCALHOST, closed_dsn

pytestmark = pytest.mark.feature


class OrdersRow(Document):
    n: int = 0
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "orders"


MODELS: tuple[type[Document], ...] = (OrdersRow,)


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    await init_on(scratch_db, *MODELS, skip_indexes=True)
    return MODELS


PASSWORD = "a long password"
COUNT = {"collection": "orders", "pipeline": [{"$count": "n"}]}
SERVER = AdminConfig(
    run=RunMode.SERVER, secret=SERVER_SECRET, secure_cookies=False
)
LOCAL_TOKEN = {"X-CSRF-Token": csrf_token(KEY)}


@pytest.fixture
async def shop(scratch_db: AsyncDatabase[Any]) -> AsyncDatabase[Any]:
    await scratch_db["orders"].insert_many([{"n": i} for i in range(5)])
    return scratch_db


async def test_the_local_mode_keeps_saved_queries_in_memory_only(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    saved = await client.post(
        "/c/orders/query/save",
        data={"q": json.dumps(COUNT), "name": "count_all"},
        headers=LOCAL_TOKEN,
    )
    assert saved.status_code == 303
    assert "count_all" in (await client.get("/c/orders/query")).text
    assert (
        "_beanie_admin_saved_queries" not in await shop.list_collection_names()
    )


@pytest.fixture
async def people(shop: AsyncDatabase[Any]) -> None:
    accounts = Accounts(shop)
    await accounts._start(indexes=True)
    editor = preset("editor").role("editor")
    await accounts.create_role(editor)
    viewer = AccessRole(
        name="viewer_no_query",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights=frozenset({Right.READ}),
    )
    await accounts.create_role(viewer)
    await accounts.create_user("root", [ADMINISTRATOR.name], password=PASSWORD)
    await accounts.create_user("ann", [editor.name], password=PASSWORD)
    await accounts.create_user("bob", [editor.name], password=PASSWORD)
    await accounts.create_user("vic", [viewer.name], password=PASSWORD)


@pytest.fixture
async def panel(
    make_client: Callable[..., Any], people: None
) -> AsyncIterator[Callable[[str], Any]]:
    apps: dict[str, Any] = {}
    async with AsyncExitStack() as stack:

        async def visit(name: str) -> AdminClient:
            if "app" not in apps:
                made = await make_client(SERVER, signed_in=False)
                apps["app"] = made.app
            client = await stack.enter_async_context(
                AdminClient(
                    transport=httpx2.ASGITransport(app=apps["app"]),
                    base_url="http://testserver",
                    headers={"Host": LOCALHOST},
                )
            )
            client.app = apps["app"]
            signed = await client.post(
                "/login",
                data={"username": name, "password": PASSWORD},
                headers={"x-csrf-token": login_csrf(SERVER_SECRET)},
            )
            assert signed.status_code == 303
            page = await client.get("/")
            client.headers["x-csrf-token"] = csrf_from_html(page.text)
            return client

        yield visit


async def save(
    client: AdminClient, name: str = "count_all"
) -> httpx2.Response:
    return await client.post(
        "/c/orders/query/save",
        data={"q": json.dumps(COUNT), "name": name},
    )


async def test_a_shared_panel_keeps_saved_queries_in_the_database(
    panel: Callable[[str], Any], shop: AsyncDatabase[Any]
) -> None:
    ann = await panel("ann")
    assert (await save(ann)).status_code == 303
    doc = await shop["_beanie_admin_saved_queries"].find_one(
        {"name": "count_all"}
    )
    assert doc is not None
    assert "kind" not in doc
    assert doc["owner_name"] == "ann"
    assert doc["owner_id"] != "ann"
    assert doc["name"] == "count_all"


async def test_another_person_does_not_see_the_query(
    panel: Callable[[str], Any], shop: AsyncDatabase[Any]
) -> None:
    ann = await panel("ann")
    await save(ann)
    bob = await panel("bob")
    page = await bob.get("/c/orders/query")
    assert "count_all" not in page.text
    used = await bob.get("/c/orders/query?use=count_all")
    assert '"$count": "n"' not in unescape(used.text)


async def test_the_owner_and_an_administrator_see_and_use_the_query(
    panel: Callable[[str], Any], shop: AsyncDatabase[Any]
) -> None:
    ann = await panel("ann")
    await save(ann)
    root = await panel("root")
    for person in (ann, root):
        page = await person.get("/c/orders/query")
        assert "count_all" in page.text
        used = await person.get("/c/orders/query?use=count_all")
        assert used.status_code == 200
        assert '"$count"' in unescape(used.text)


async def test_only_the_owner_or_an_administrator_changes_it(
    panel: Callable[[str], Any], shop: AsyncDatabase[Any]
) -> None:
    ann = await panel("ann")
    await save(ann)
    bob = await panel("bob")
    kept = await save(bob)
    assert kept.status_code == 303
    assert await shop["_beanie_admin_saved_queries"].count_documents({}) == 2
    deleted = await bob.post(
        "/c/orders/query/delete", data={"name": "count_all"}
    )
    assert deleted.status_code == 303
    again = await bob.post(
        "/c/orders/query/delete", data={"name": "count_all"}
    )
    assert again.status_code == 400
    assert "no saved query" in again.text
    assert "ann" not in again.text.replace("count_all", "")
    assert await shop["_beanie_admin_saved_queries"].count_documents({}) == 1
    root = await panel("root")
    page = await root.get("/c/orders/query")
    assert "count_all" in page.text
    assert "ann" in page.text
    gone = await root.post(
        "/c/orders/query/delete", data={"name": "count_all"}
    )
    assert gone.status_code == 303
    assert await shop["_beanie_admin_saved_queries"].count_documents({}) == 0


async def test_the_owner_may_delete_their_own_query(
    panel: Callable[[str], Any], shop: AsyncDatabase[Any]
) -> None:
    ann = await panel("ann")
    await save(ann)
    gone = await ann.post("/c/orders/query/delete", data={"name": "count_all"})
    assert gone.status_code == 303
    assert await shop["_beanie_admin_saved_queries"].count_documents({}) == 0


async def _journal_rows(
    db: AsyncDatabase[Any], action: str | None = None
) -> list[dict[str, Any]]:
    wanted: dict[str, Any] = {"security": False}
    if action is not None:
        wanted["action"] = action
    return [
        row
        async for row in db[journal_collection(SERVICE_COLLECTION)]
        .find(wanted)
        .sort("_id", 1)
    ]


async def _user_id(db: AsyncDatabase[Any], name: str) -> str:
    accounts = Accounts(db)
    await accounts._start()
    uid = (await accounts.get_user(name)).id
    assert uid is not None
    return uid


async def test_panel_saved_query_create_overwrite_and_delete_write_edit_log_entries(
    panel: Callable[[str], Any], shop: AsyncDatabase[Any]
) -> None:
    ann = await panel("ann")
    ann_id = await _user_id(shop, "ann")

    # Create
    created = await save(ann, "big")
    assert created.status_code == 303

    # Overwrite
    overwritten = await save(ann, "big")
    assert overwritten.status_code == 303

    # Delete own query
    deleted = await ann.post("/c/orders/query/delete", data={"name": "big"})
    assert deleted.status_code == 303

    rows = await _journal_rows(shop)
    assert [row["action"] for row in rows] == [
        "saved_save",
        "saved_save",
        "saved_delete",
    ]
    for row in rows:
        assert (row["user"], row["via"], row["token"]) == (
            ann_id,
            "panel",
            None,
        )
        assert row["collection"] == "orders"
        assert row["status"] == "done"
        assert row["affected"] == 1

    assert rows[0]["detail"] == {
        "name": "big",
        "collection": "orders",
        "overwrite": False,
    }
    assert rows[1]["detail"] == {
        "name": "big",
        "collection": "orders",
        "overwrite": True,
    }
    assert rows[2]["detail"] == {"name": "big", "owner": ann_id}


async def test_panel_admin_deleting_another_users_saved_query_logs_actor_and_owner(
    panel: Callable[[str], Any], shop: AsyncDatabase[Any]
) -> None:
    ann_id = await _user_id(shop, "ann")
    root_id = await _user_id(shop, "root")

    ann = await panel("ann")
    assert (await save(ann, "ann_report")).status_code == 303

    root = await panel("root")
    deleted = await root.post(
        "/c/orders/query/delete", data={"name": "ann_report"}
    )
    assert deleted.status_code == 303

    delete_rows = await _journal_rows(shop, "saved_delete")
    assert len(delete_rows) == 1
    row = delete_rows[0]
    assert (row["user"], row["via"], row["token"]) == (root_id, "panel", None)
    assert row["collection"] == "orders"
    assert row["status"] == "done"
    assert row["affected"] == 1
    assert row["detail"] == {"name": "ann_report", "owner": ann_id}


async def test_panel_saving_from_analysis_writes_edit_log_entries_for_create_and_overwrite(
    panel: Callable[[str], Any], shop: AsyncDatabase[Any]
) -> None:
    ann = await panel("ann")
    ann_id = await _user_id(shop, "ann")

    first = await ann.post(
        "/c/orders/analysis/save",
        data={"name": "filtered_orders", "s": ["filter|n|is|1"]},
    )
    assert first.status_code == 303, first.text[-500:]

    second = await ann.post(
        "/c/orders/analysis/save",
        data={"name": "filtered_orders", "s": ["filter|n|is|2"]},
    )
    assert second.status_code == 303, second.text[-500:]

    rows = await _journal_rows(shop, "saved_save")
    assert len(rows) == 2
    assert rows[0]["detail"] == {
        "name": "filtered_orders",
        "collection": "orders",
        "overwrite": False,
    }
    assert rows[1]["detail"] == {
        "name": "filtered_orders",
        "collection": "orders",
        "overwrite": True,
    }
    for row in rows:
        assert (row["user"], row["via"], row["token"]) == (
            ann_id,
            "panel",
            None,
        )
        assert row["collection"] == "orders"
        assert row["status"] == "done"
        assert row["affected"] == 1


async def test_panel_home_query_save_and_delete_record_query_collection(
    panel: Callable[[str], Any], shop: AsyncDatabase[Any]
) -> None:
    ann = await panel("ann")
    ann_id = await _user_id(shop, "ann")

    saved = await ann.post(
        "/query/save",
        data={"q": json.dumps(COUNT), "name": "home_count"},
    )
    assert saved.status_code == 303

    deleted = await ann.post("/query/delete", data={"name": "home_count"})
    assert deleted.status_code == 303

    rows = await _journal_rows(shop)
    assert [row["action"] for row in rows] == ["saved_save", "saved_delete"]
    for row in rows:
        assert (row["user"], row["via"], row["token"]) == (
            ann_id,
            "panel",
            None,
        )
        assert row["collection"] == "orders"
        assert row["status"] == "done"
        assert row["affected"] == 1
    assert rows[0]["detail"] == {
        "name": "home_count",
        "collection": "orders",
        "overwrite": False,
    }
    assert rows[1]["detail"] == {"name": "home_count", "owner": ann_id}


async def test_panel_admin_saving_under_another_users_query_name_logs_overwrite_false(
    panel: Callable[[str], Any], shop: AsyncDatabase[Any]
) -> None:
    ann = await panel("ann")
    root = await panel("root")
    root_id = await _user_id(shop, "root")

    assert (await save(ann, "shared_name")).status_code == 303
    assert (await save(root, "shared_name")).status_code == 303

    rows = await _journal_rows(shop, "saved_save")
    assert len(rows) == 2
    root_row = rows[1]
    assert (root_row["user"], root_row["via"], root_row["token"]) == (
        root_id,
        "panel",
        None,
    )
    assert root_row["detail"] == {
        "name": "shared_name",
        "collection": "orders",
        "overwrite": False,
    }


async def test_panel_refused_saved_query_requests_write_no_journal_entries(
    panel: Callable[[str], Any], shop: AsyncDatabase[Any]
) -> None:
    ann = await panel("ann")
    assert (await save(ann, "ann_only")).status_code == 303
    initial = len(await _journal_rows(shop))

    # Viewer without Right.QUERY is refused on both query save and analysis save
    vic = await panel("vic")
    no_query_save = await save(vic, "vic_q")
    assert no_query_save.status_code in (400, 403)
    no_query_analysis = await vic.post(
        "/c/orders/analysis/save",
        data={"name": "vic_a", "s": ["filter|n|is|1"]},
    )
    assert no_query_analysis.status_code in (400, 403)

    # Non-admin bob cannot delete ann's query
    bob = await panel("bob")
    bad_delete = await bob.post(
        "/c/orders/query/delete", data={"name": "ann_only"}
    )
    assert bad_delete.status_code == 400
    assert "no saved query" in bad_delete.text

    # Invalid JSON query is refused
    bad_json = await ann.post(
        "/c/orders/query/save",
        data={"q": "{not json", "name": "bad_q"},
    )
    assert bad_json.status_code == 400

    assert len(await _journal_rows(shop)) == initial
    assert await _journal_rows(shop, "saved_delete") == []


async def test_deleting_a_query_says_when_the_database_cannot_be_reached() -> (
    None
):
    async with open_admin_client(
        config=AdminConfig(key=KEY, connect_timeout_ms=200),
        uri=closed_dsn("unreachable_delete", timeout_ms=200),
    ) as client:
        reply = await client.post(
            "/query/delete",
            data={"name": "count_all"},
            headers=LOCAL_TOKEN,
        )
    assert reply.status_code == 503
    assert "The database cannot be reached" in reply.text


async def test_panel_saved_query_and_analysis_fail_closed_when_journal_unwritable(
    panel: Callable[[str], Any], shop: AsyncDatabase[Any]
) -> None:
    ann = await panel("ann")
    assert (await save(ann, "kept_query")).status_code == 303

    await refuse_edit_log_writes(shop)

    # Query save fails closed
    failed_save = await save(ann, "blocked_query")
    assert failed_save.status_code == 400
    assert "nothing was changed" in failed_save.text.lower()
    assert (
        await shop["_beanie_admin_saved_queries"].find_one(
            {"name": "blocked_query"}
        )
        is None
    )

    # Analysis save fails closed
    failed_analysis = await ann.post(
        "/c/orders/analysis/save",
        data={"name": "blocked_analysis", "s": ["filter|n|is|1"]},
    )
    assert failed_analysis.status_code == 400
    assert "nothing was changed" in failed_analysis.text.lower()
    assert (
        await shop["_beanie_admin_saved_queries"].find_one(
            {"name": "blocked_analysis"}
        )
        is None
    )

    # Query delete fails closed
    failed_delete = await ann.post(
        "/c/orders/query/delete", data={"name": "kept_query"}
    )
    assert failed_delete.status_code == 400
    assert "nothing was changed" in failed_delete.text.lower()
    assert (
        await shop["_beanie_admin_saved_queries"].find_one(
            {"name": "kept_query"}
        )
        is not None
    )
