"""Feature tests for panel export/history rights and request principal resolution."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from pydantic import ConfigDict
from pymongo.asynchronous.database import AsyncDatabase
from starlette.requests import Request
from starlette.responses import JSONResponse

from beanie import Document
from beanie._modes import Mode
from beanie._rights import Right
from beanie.platform.access import AccessRole, Collections, Principal, RunMode
from beanie.platform.access._journal import Journal
from beanie.platform.admin import AdminConfig
from beanie.platform.admin._principal import principal_of
from tests.support.admin import SERVER_SECRET, AdminClient
from tests.support.database import init_on

pytestmark = pytest.mark.feature


class ItemsRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "items"


MODELS: tuple[type[Document], ...] = (ItemsRow,)


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    await init_on(scratch_db, *MODELS, skip_indexes=True)
    return MODELS


EMBEDDED = AdminConfig(run=RunMode.EMBEDDED, secret=SERVER_SECRET)
READ = frozenset({Right.READ, Right.QUERY})


def person(
    rights: frozenset[Right] = READ | {Right.EXPORT, Right.HISTORY},
) -> Principal:
    return Principal(
        name="ada", user_id="ada",
        roles=(
            AccessRole(
                name="reader",
                mode=Mode.READ_ONLY,
                collections=Collections.ALL,
                rights=rights,
            ),
        ),
    )


@pytest.fixture
async def items(
    scratch_db: AsyncDatabase[Any],
) -> tuple[AsyncDatabase[Any], Any]:
    inserted = await scratch_db["items"].insert_one({"name": "pen"})
    return scratch_db, inserted.inserted_id


async def client_for(
    make_client: Callable[..., Any], user: Principal
) -> AdminClient:
    return await make_client(EMBEDDED, auth=lambda request: user)


# ----------------------------------------------------------- export & history


async def test_a_reader_of_the_host_exports_and_sees_history(
    items: tuple[AsyncDatabase[Any], str], make_client: Callable[..., Any]
) -> None:
    _, doc_id = items
    client = await client_for(make_client, person())
    exported = await client.get("/c/items/export?format=json")
    assert exported.status_code == 200
    assert "pen" in exported.text
    page = await client.get(f"/c/items/d/{doc_id}")
    assert "History" in page.text
    assert "Export" in (await client.get("/c/items")).text


async def test_a_role_without_export_cannot_export(
    items: tuple[AsyncDatabase[Any], str], make_client: Callable[..., Any]
) -> None:
    client = await client_for(make_client, person(READ))
    answer = await client.get("/c/items/export?format=json")
    assert answer.status_code == 403
    assert "Export is not among the rights you hold" in answer.text
    assert "As JSON" not in (await client.get("/c/items")).text


async def test_a_role_with_export_exports(
    items: tuple[AsyncDatabase[Any], str], make_client: Callable[..., Any]
) -> None:
    client = await client_for(make_client, person(READ | {Right.EXPORT}))
    exported = await client.get("/c/items/export?format=json")
    assert exported.status_code == 200
    assert "pen" in exported.text
    assert "As JSON" in (await client.get("/c/items")).text


async def test_a_role_without_history_has_no_history_tab(
    items: tuple[AsyncDatabase[Any], Any], make_client: Callable[..., Any]
) -> None:
    db, doc_id = items
    journal = Journal(db)
    entry = await journal.begin(
        action="update",
        collection="items",
        doc_ids=[doc_id],
        detail={"secret_note": "history-only-marker"},
        user="ada",
    )
    await journal.finish(entry, ok=True, affected=1)
    client = await client_for(make_client, person(READ | {Right.EXPORT}))
    for suffix in ("", "?view=history", "?view=json"):
        page = await client.get(f"/c/items/d/{doc_id}{suffix}")
        assert page.status_code == 200, suffix
        assert "?view=history" not in page.text, suffix
        assert "history-only-marker" not in page.text, suffix


async def test_a_role_with_history_has_the_tab_and_sees_entries(
    items: tuple[AsyncDatabase[Any], Any], make_client: Callable[..., Any]
) -> None:
    db, doc_id = items
    journal = Journal(db)
    entry = await journal.begin(
        action="update",
        collection="items",
        doc_ids=[doc_id],
        detail={"changes": {"name": {"old": "pen", "new": "ink"}}},
        user="ada",
    )
    await journal.finish(entry, ok=True, affected=1)
    client = await client_for(make_client, person(READ | {Right.HISTORY}))
    page = await client.get(f"/c/items/d/{doc_id}")
    assert page.status_code == 200
    assert "?view=history" in page.text
    history = await client.get(f"/c/items/d/{doc_id}?view=history")
    assert history.status_code == 200
    assert "ada" in history.text
    assert ">done<" in history.text


async def test_a_reader_of_the_host_holds_no_more_than_a_reader(
    items: tuple[AsyncDatabase[Any], str], make_client: Callable[..., Any]
) -> None:
    client = await client_for(make_client, person())
    page = await client.get("/c/items")
    assert "Delete selected" not in page.text


# ------------------------------------------------------------------ principal


async def test_the_owner_of_a_real_local_panel_is_the_owner(
    make_client: Callable[..., Any],
) -> None:
    client = await make_client()

    def who(request: Request) -> JSONResponse:
        found = principal_of(request)
        return JSONResponse(
            {"local": found.local, "admin": found.administrator}
        )

    client.app.add_route("/__who", who)
    answer = await client.get("/__who")
    assert answer.status_code == 200, answer.text
    assert answer.json() == {"local": True, "admin": True}


async def test_the_embedded_panel_never_gives_the_owner(
    make_client: Callable[..., Any],
) -> None:
    client = await make_client(
        EMBEDDED,
        auth=lambda request: Principal(name="ada", user_id="ada"),
    )

    def who(request: Request) -> JSONResponse:
        found = principal_of(request)
        return JSONResponse({"local": found.local, "name": found.name})

    client.app.add_route("/__who", who)
    answer = await client.get("/__who")
    assert answer.status_code == 200
    assert answer.json() == {"local": False, "name": "ada"}
