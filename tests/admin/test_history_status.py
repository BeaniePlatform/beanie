"""Feature tests for document history status display and single-entry panel edits."""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie.platform.access._journal import Journal, journal_collection
from beanie.platform.admin import AdminConfig
from tests.support.admin import EMBEDDED_TOKEN, KEY, AdminClient
from tests.support.database import init_on

pytestmark = pytest.mark.feature

STORE = "_beanie_admin"


class Item(Document):
    name: str = ""

    class Settings:
        name = "items"


MODELS: tuple[type[Document], ...] = (Item,)


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    await init_on(scratch_db, *MODELS, skip_indexes=True)
    return MODELS


@pytest.fixture
async def doc(
    scratch_db: AsyncDatabase[Any],
) -> tuple[AsyncDatabase[Any], Any]:
    await init_on(scratch_db, Item)
    inserted = await scratch_db["items"].insert_one({"name": "pen"})
    return scratch_db, inserted.inserted_id


async def entry_for(
    db: AsyncDatabase[Any],
    doc_id: Any,
    *,
    age_seconds: int = 0,
    status: str = "pending",
    **extra: Any,
) -> None:
    journal = Journal(db)
    entry = await journal.begin(
        action="update",
        collection="items",
        doc_ids=[doc_id],
        detail={"changes": {}},
        user="ann",
    )
    when = dt.datetime.now(dt.UTC) - dt.timedelta(seconds=age_seconds)
    await db[journal_collection(STORE)].update_one(
        {"_id": entry}, {"$set": {"at": when, "status": status, **extra}}
    )


async def history(client: AdminClient, doc_id: Any) -> str:
    return (await client.get(f"/c/items/d/{doc_id}?view=history")).text


async def test_an_old_pending_entry_is_unknown_not_failed(
    doc: tuple[AsyncDatabase[Any], Any],
    make_embedded_client: Callable[..., Any],
) -> None:
    db, doc_id = doc
    await entry_for(db, doc_id, age_seconds=3600)
    page = await history(await make_embedded_client(), doc_id)
    assert ">unknown<" in page
    assert ">failed<" not in page


async def test_a_young_pending_entry_is_in_progress(
    doc: tuple[AsyncDatabase[Any], Any],
    make_embedded_client: Callable[..., Any],
) -> None:
    db, doc_id = doc
    await entry_for(db, doc_id, age_seconds=1)
    page = await history(await make_embedded_client(), doc_id)
    assert ">in progress<" in page


async def test_a_partly_unknown_failure_says_so(
    doc: tuple[AsyncDatabase[Any], Any],
    make_embedded_client: Callable[..., Any],
) -> None:
    db, doc_id = doc
    await entry_for(
        db, doc_id, age_seconds=60, status="failed_partial_unknown"
    )
    page = await history(await make_embedded_client(), doc_id)
    assert "some rows may have changed" in page


async def test_a_closed_entry_keeps_its_word(
    doc: tuple[AsyncDatabase[Any], Any],
    make_embedded_client: Callable[..., Any],
) -> None:
    db, doc_id = doc
    await entry_for(db, doc_id, age_seconds=60, status="done")
    await entry_for(db, doc_id, age_seconds=60, status="failed")
    page = await history(await make_embedded_client(), doc_id)
    assert ">done<" in page
    assert ">failed<" in page


async def test_one_edit_in_the_panel_is_one_entry(
    doc: tuple[AsyncDatabase[Any], Any],
    make_embedded_client: Callable[..., Any],
) -> None:
    db, doc_id = doc
    client = await make_embedded_client(models=[Item])
    assert (
        await db[journal_collection(STORE)].count_documents(
            {"security": False}
        )
        == 0
    )
    reply = await client.post(
        "/c/items/inline",
        json={
            "documents": [
                {
                    "id": str(doc_id),
                    "fields": [
                        {
                            "name": "name",
                            "old": "pen",
                            "new": "ink",
                            "force": False,
                        }
                    ],
                }
            ]
        },
        headers=EMBEDDED_TOKEN,
    )
    assert reply.json()["results"][0]["status"] == "saved", reply.text
    rows = [
        r
        async for r in db[journal_collection(STORE)].find({"security": False})
    ]
    assert len(rows) == 1
    assert (rows[0]["via"], rows[0]["status"]) == ("panel", "done")
    assert rows[0]["detail"]["changes"]["name"] == {"changed": True}


async def test_an_interrupted_entry_says_the_change_may_have_been_made(
    doc: tuple[AsyncDatabase[Any], Any],
    make_embedded_client: Callable[..., Any],
) -> None:
    db, doc_id = doc
    await entry_for(db, doc_id, age_seconds=60, status="interrupted")
    page = await history(await make_embedded_client(), doc_id)
    assert "interrupted, the change may have been made" in page


async def test_a_history_that_cannot_be_read_is_not_shown_as_empty(
    doc: tuple[AsyncDatabase[Any], Any], make_client: Callable[..., Any]
) -> None:
    db, doc_id = doc
    client = await make_client()
    # the local panel keeps its log in memory, which cannot fail: give the
    # state the journal of a database whose log collection cannot be read
    state = client.app.state.admin
    await state.ensure(None)
    state.journal = Journal(db)
    await db.create_collection(
        journal_collection(STORE),
        viewOn="items",
        pipeline=[{"$match": {"$expr": {"$divide": [1, 0]}}}],
    )
    page = await history(client, doc_id)
    assert "The history cannot be read" in page
    assert "No changes were made" not in page


async def test_a_panel_with_the_history_off_still_shows_the_document(
    doc: tuple[AsyncDatabase[Any], Any], make_client: Callable[..., Any]
) -> None:
    _, doc_id = doc
    client = await make_client(AdminConfig(key=KEY, history=False))
    response = await client.get(f"/c/items/d/{doc_id}")
    assert response.status_code == 200
    assert "pen" in response.text


async def test_a_damaged_row_is_a_flagged_line_on_every_view_of_the_document(
    doc: tuple[AsyncDatabase[Any], Any],
    make_embedded_client: Callable[..., Any],
) -> None:
    db, doc_id = doc
    await entry_for(db, doc_id, age_seconds=60, status="done")
    await db[journal_collection(STORE)].insert_many(
        [
            {
                "security": False,
                "collection": "items",
                "doc_ids": [doc_id],
                "action": "no_time",
                "status": "done",
            },
            {
                "security": False,
                "collection": "items",
                "doc_ids": [doc_id],
                "at": dt.datetime.now(dt.UTC),
                "action": "no_detail",
                "status": "done",
                "detail": None,
                "via": None,
            },
        ]
    )
    client = await make_embedded_client()
    page = await history(client, doc_id)
    assert page.count("damaged row") == 2
    assert ">done<" in page
    assert "no_time" not in page
    plain = await client.get(f"/c/items/d/{doc_id}")
    assert plain.status_code == 200
