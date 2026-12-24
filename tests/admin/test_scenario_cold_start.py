"""First-hour journeys of the panel: pages of an unused model, add/edit/delete, actions, query, analysis and export."""

from __future__ import annotations

import csv
import datetime as dt
import functools
import io
import json
import re
import threading
from collections.abc import Callable
from typing import Any
from urllib.parse import quote

import pytest
from bson import ObjectId
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie.fields import PydanticObjectId
from beanie.platform.access._accounts import SERVICE_COLLECTION
from beanie.platform.admin import ActionContext, AdminConfig, ModelAdmin
from tests.support.admin import KEY, AdminClient
from tests.support.admin_flow import (
    TOKEN,
    add_document,
    edit_inline,
)
from tests.support.database import init_on

pytestmark = pytest.mark.scenario


class Note(Document):
    title: str

    class Settings:
        name = "cold_notes"


class Todo(Document):
    title: str
    done: bool = False

    class Settings:
        name = "cold_todos"
        use_state_management = True


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    models: tuple[type[Document], ...] = (Note, Todo, Order, Buyer, Tool)
    await init_on(scratch_db, *models)
    return models


async def test_adm_01_every_page_of_an_unused_model_opens_and_writes_nothing(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    before = sorted(await scratch_db.list_collection_names())
    client = await make_client(models=[Note])
    for path in (
        "/",
        "/c/cold_notes",
        "/c/cold_notes?view=json",
        "/c/cold_notes?view=table",
        "/c/cold_notes/schema",
        "/c/cold_notes/indexes",
        "/c/cold_notes/stats",
    ):
        answer = await client.get(path)
        assert answer.status_code == 200, (path, answer.text[:300])
    home = await client.get("/")
    assert "cold_notes" in home.text
    assert (await client.get(f"/?key={KEY}")).status_code == 200
    for view in ("", "?view=json", "?view=table"):
        empty = await client.get("/c/cold_notes" + view)
        assert "No documents." in empty.text, view
    assert sorted(await scratch_db.list_collection_names()) == before
    assert await scratch_db["cold_notes"].count_documents({}) == 0


async def _history(client: AdminClient, doc_id: Any) -> str:
    """The entries of the history tab of a document (not the document text)."""
    page = await client.get(f"/c/cold_todos/d/{doc_id}?view=history")
    assert page.status_code == 200, page.text[:300]
    return page.text.split('<div class="doc">')[1]


async def test_adm_02_a_todo_is_added_listed_edited_and_deleted(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await make_client(models=[Todo])
    assert (await client.get("/c/cold_todos/new")).status_code == 200
    saved = await add_document(client, "cold_todos", '{"title": "Buy milk"}')
    assert saved.status_code == 303
    flashed = await client.get(saved.headers["location"])
    assert "Added by object" in flashed.text
    row = await scratch_db["cold_todos"].find_one()
    assert row is not None
    assert (row["title"], row["done"]) == ("Buy milk", False)
    doc_id = row["_id"]
    for view in ("", "?view=json", "?view=table"):
        page = await client.get("/c/cold_todos" + view)
        assert page.status_code == 200
        assert "Buy milk" in page.text, view

    changed = await edit_inline(
        client, "cold_todos", doc_id, {"title": "Buy oat milk", "done": "true"}
    )
    assert changed["status"] == "saved", changed
    row = await scratch_db["cold_todos"].find_one({"_id": doc_id})
    assert row is not None
    assert (row["title"], row["done"]) == ("Buy oat milk", True)

    history = await _history(client, doc_id)
    assert re.findall(r"</strong>\s*(\w+)", history) == ["change", "insert"]
    assert "title changed" in history
    assert "Buy oat milk" not in history
    assert "Buy milk" not in history

    asked = await client.get(f"/c/cold_todos/d/{doc_id}/delete")
    assert asked.status_code == 200
    gone = await client.post(
        f"/c/cold_todos/d/{doc_id}/delete", data={}, headers=TOKEN
    )
    assert gone.status_code == 303, gone.text[:500]
    assert await scratch_db["cold_todos"].count_documents({}) == 0
    entries = await client.app.state.admin.journal.entries(
        "cold_todos", doc_id
    )
    assert [e.action for e in entries] == ["delete", "change", "insert"]
    assert set(entries[1].detail["changes"]) == {"title", "done"}
    assert "Buy" not in json.dumps(
        [e.model_dump() for e in entries], default=str
    )


class Order(Document):
    n: int
    status: str
    created: dt.datetime
    buyer_id: PydanticObjectId | None = None
    note: str = ""

    class Settings:
        name = "cold_orders"
        indexes = ["status"]


class Buyer(Document):
    name: str
    country: str

    class Settings:
        name = "cold_buyers"


class Tool(Document):
    name: str
    archived: bool = False

    class Settings:
        name = "cold_tools"


BUYER = ObjectId()


async def _orders(db: AsyncDatabase[Any], count: int = 20) -> None:
    await db["cold_buyers"].insert_one(
        {"_id": BUYER, "name": "Ann", "country": "NO"}
    )
    await db["cold_orders"].insert_many(
        [
            {
                "n": i,
                "status": "paid" if i % 2 else "open",
                "created": dt.datetime(2026, 1, 1, tzinfo=dt.UTC)
                + dt.timedelta(days=i),
                "buyer_id": BUYER,
                "note": "x" * 3000 if i == 3 else "short",
            }
            for i in range(count)
        ]
    )


async def test_adm_06_a_plain_and_a_decorated_action_both_run_and_are_logged(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    threads: list[int] = []

    def tag_sync(context: ActionContext) -> str:
        """Tag the selected tools synchronously."""
        threads.append(threading.get_ident())
        return f"Tagged {len(context.ids)} tools."

    def wrapped(function: Callable[..., Any]) -> Callable[..., Any]:
        @functools.wraps(function)
        def inner(context: ActionContext) -> Any:
            return function(context)

        return inner

    @wrapped
    async def archive_async(context: ActionContext) -> str:
        """Archive the selected tools."""
        threads.append(threading.get_ident())
        await context.model.find({"_id": {"$in": context.ids}}).update(
            {"$set": {"archived": True}}
        )
        return "Archived with the decorated action."

    class ToolAdmin(ModelAdmin):
        actions = [tag_sync, archive_async]

    await scratch_db["cold_tools"].insert_many(
        [{"name": "Anvil"}, {"name": "Hammer"}]
    )
    ids = [str(d["_id"]) async for d in scratch_db["cold_tools"].find()]
    client = await make_client(models=[Tool], registry={Tool: ToolAdmin})
    for name, message in (
        ("tag_sync", "Tagged 2 tools."),
        ("archive_async", "Archived with the decorated action."),
    ):
        page = await client.post(
            "/c/cold_tools/action",
            data={"action": name, "id": ids},
            headers=TOKEN,
        )
        assert page.status_code == 200
        assert name in page.text
        done = await client.post(
            "/c/cold_tools/action/run",
            data={"action": name, "id": ids},
            headers=TOKEN,
        )
        assert done.status_code == 200
        assert message in done.text
    assert threads[0] != threading.get_ident()
    assert threads[1] == threading.get_ident()
    assert await scratch_db["cold_tools"].count_documents(
        {"archived": True}
    ) == len(ids)
    for doc_id in ids:
        history = await client.get(f"/c/cold_tools/d/{doc_id}?view=history")
        assert "action:tag_sync" in history.text
        assert "action:archive_async" in history.text
    assert SERVICE_COLLECTION not in await scratch_db.list_collection_names()


async def test_adm_07_a_query_is_run_explained_saved_used_and_deleted_in_memory(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    await _orders(scratch_db)
    before = sorted(await scratch_db.list_collection_names())
    client = await make_client(models=[Order, Buyer])
    query = {
        "collection": "cold_orders",
        "pipeline": [
            {
                "$match": {
                    "created": {"$gte": {"$date": "2026-01-10T00:00:00Z"}},
                    "buyer_id": {"$oid": str(BUYER)},
                    "status": "paid",
                }
            },
            {"$project": {"n": 1, "status": 1}},
        ],
    }
    ran = await client.get(
        "/c/cold_orders/query", params={"q": json.dumps(query)}
    )
    assert ran.status_code == 200, ran.text[:500]
    assert "documents read through" in ran.text
    assert "status_1" in ran.text
    assert re.search(r">1[1579]<|>1[1579]\s*<", ran.text)

    plan = await client.get(
        "/c/cold_orders/query",
        params={"q": json.dumps(query), "mode": "plan"},
    )
    assert plan.status_code == 200
    assert "only explained, not run" in plan.text

    saved = await client.post(
        "/c/cold_orders/query/save",
        data={"q": json.dumps(query), "name": "paid_orders"},
        headers=TOKEN,
    )
    assert saved.status_code == 303
    assert "use=paid_orders" in saved.headers["location"]
    used = await client.get("/c/cold_orders/query?use=paid_orders")
    assert used.status_code == 200
    assert "paid_orders" in used.text
    assert "$gte" in used.text

    gone = await client.post(
        "/c/cold_orders/query/delete",
        data={"name": "paid_orders"},
        headers=TOKEN,
    )
    assert gone.status_code == 303
    again = await client.get("/c/cold_orders/query?use=paid_orders")
    assert "no saved query" in again.text
    assert sorted(await scratch_db.list_collection_names()) == before


async def test_adm_08_an_analysis_shows_its_python_and_pipeline_and_is_saved(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    await _orders(scratch_db)
    client = await make_client(models=[Order, Buyer])
    steps = "".join(
        "&s=" + quote(step)
        for step in (
            "join|cold_buyers|buyer_id|_id|inner",
            "filter|status|is|paid",
            "group|status|n=count,biggest=max:n",
            "sort|n|desc",
            "limit|5",
        )
    )
    page = await client.get("/c/cold_orders/analysis?" + steps[1:])
    assert page.status_code == 200, page.text[:500]
    assert "paid" in page.text
    cells = re.findall(r'<td class="cell[^"]*"[^>]*>([^<]*)</td>', page.text)
    assert cells == ["paid", "10", "19"], page.text[page.text.find("<main") :][
        :3000
    ]
    assert ">Python<" in page.text
    python = await client.get(
        "/c/cold_orders/analysis?" + steps[1:] + "&view=python"
    )
    assert "Python (Beanie Frame)" in python.text
    assert "Frame(Order)" in re.sub(r"<[^>]+>", "", python.text)
    pipeline = await client.get(
        "/c/cold_orders/analysis?" + steps[1:] + "&view=pipeline"
    )
    assert "$lookup" in pipeline.text
    assert "$group" in pipeline.text
    foot = page.text.split('class="an-foot"')[1]
    assert "documents read" in foot
    assert 'class="pill pill-ok">exact' in page.text

    saved = await client.post(
        "/c/cold_orders/analysis/save",
        data={
            "name": "paid_by_status",
            "s": [
                "join|cold_buyers|buyer_id|_id|inner",
                "filter|status|is|paid",
                "group|status|n=count",
            ],
        },
        headers=TOKEN,
    )
    assert saved.status_code == 303
    assert "/c/cold_orders/query" in saved.headers["location"]
    assert "use=paid_by_status" in saved.headers["location"]
    opened = await client.get(saved.headers["location"])
    assert opened.status_code == 200
    assert "$group" in opened.text


async def test_adm_10_an_export_follows_the_filter_the_ticks_and_the_limit(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    await _orders(scratch_db)
    client = await make_client(
        AdminConfig(key=KEY, default_limit=7, max_limit=7),
        models=[Order, Buyer],
    )
    filtered = await client.get(
        "/c/cold_orders/export",
        params={"format": "csv", "f": "status|is|paid", "sort": "-n"},
    )
    rows = list(csv.DictReader(io.StringIO(filtered.text)))
    assert [r["n"] for r in rows] == ["19", "17", "15", "13", "11", "9", "7"]
    assert filtered.headers["x-export-truncated"] == "true"
    assert {r["status"] for r in rows} == {"paid"}

    chosen = [
        str(d["_id"])
        async for d in scratch_db["cold_orders"].find({"n": {"$in": [3, 4]}})
    ]
    ticked = await client.get(
        "/c/cold_orders/export", params={"format": "json", "ids": chosen}
    )
    got = json.loads(ticked.text)
    assert sorted(d["n"] for d in got) == [3, 4]
    assert ticked.headers["x-export-truncated"] == "false"
    long_note = next(d["note"] for d in got if d["n"] == 3)
    assert long_note == "x" * 3000
