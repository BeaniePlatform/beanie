"""Documents with an integer or a text id are browsed, filtered, opened, edited and deleted."""

from __future__ import annotations

import html as unescape
import re
from collections.abc import Callable
from typing import Any
from urllib.parse import quote

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie.platform.admin._security import csrf_token
from tests.support.admin import KEY, AdminClient
from tests.support.admin_flow import edit_inline
from tests.support.database import init_on

pytestmark = pytest.mark.feature

TOKEN = {"X-CSRF-Token": csrf_token(KEY)}


class Thing(Document):
    id: int
    label: str

    class Settings:
        name = "ids_things"
        use_state_management = True


class Tag(Document):
    id: str
    label: str

    class Settings:
        name = "ids_tags"
        use_state_management = True


MODELS: tuple[type[Document], ...] = (Thing, Tag)
CASES = [("ids_things", 42, "43"), ("ids_tags", "sku-01.v2", "sku-02.v2")]


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    await init_on(scratch_db, *MODELS, skip_indexes=True)
    return MODELS


async def _seed(db: AsyncDatabase[Any], collection: str, first: Any) -> None:
    other = 43 if collection == "ids_things" else "sku-02.v2"
    await db[collection].insert_many(
        [{"_id": first, "label": "alpha"}, {"_id": other, "label": "omega"}]
    )


def _hidden(page: str, name: str) -> str:
    found = re.search(rf'name="{name}" value="([^"]*)"', page)
    assert found, page[:600]
    return unescape.unescape(found.group(1))


@pytest.mark.parametrize("collection, first, other", CASES)
async def test_the_list_shows_the_ids_and_links_to_each_document(
    make_client: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
    collection: str,
    first: Any,
    other: str,
) -> None:
    await _seed(scratch_db, collection, first)
    client = await make_client()
    for view in ("list", "table", "json"):
        page = await client.get(f"/c/{collection}?view={view}")
        assert page.status_code == 200, view
        assert "alpha" in page.text
        assert "omega" in page.text
    table = await client.get(f"/c/{collection}?view=table")
    assert f"/c/{collection}/d/{quote(str(first), safe='')}" in table.text


@pytest.mark.parametrize("collection, first, other", CASES)
async def test_a_document_opens_by_its_id(
    make_client: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
    collection: str,
    first: Any,
    other: str,
) -> None:
    await _seed(scratch_db, collection, first)
    client = await make_client()
    page = await client.get(f"/c/{collection}/d/{first}")
    assert page.status_code == 200
    assert "alpha" in page.text
    assert "omega" not in page.text
    missing = await client.get(f"/c/{collection}/d/nothing-here")
    assert missing.status_code in (400, 404)


@pytest.mark.parametrize("collection, first, other", CASES)
async def test_the_id_is_a_filter(
    make_client: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
    collection: str,
    first: Any,
    other: str,
) -> None:
    await _seed(scratch_db, collection, first)
    client = await make_client()
    page = await client.get(
        f"/c/{collection}", params={"f": f"_id|is|{first}"}
    )
    assert page.status_code == 200
    assert "alpha" in page.text
    assert "omega" not in page.text


@pytest.mark.parametrize("collection, first, other", CASES)
async def test_a_field_is_edited_and_the_id_stays(
    make_client: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
    collection: str,
    first: Any,
    other: str,
) -> None:
    await _seed(scratch_db, collection, first)
    client = await make_client()
    saved = await edit_inline(
        client, collection, first, {"label": "alpha two"}
    )
    assert saved["status"] == "saved", saved
    row = await scratch_db[collection].find_one({"_id": first})
    assert row is not None
    assert row["label"] == "alpha two"
    assert await scratch_db[collection].count_documents({}) == 2


@pytest.mark.parametrize("collection, first, other", CASES)
async def test_a_document_is_deleted_by_its_id(
    make_client: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
    collection: str,
    first: Any,
    other: str,
) -> None:
    await _seed(scratch_db, collection, first)
    client: AdminClient = await make_client()
    base = f"/c/{collection}/d/{first}"
    page = await client.get(base + "/delete")
    assert page.status_code == 200, page.text[:400]
    gone = await client.post(base + "/delete", headers=TOKEN)
    assert gone.status_code == 303, gone.text[:400]
    assert await scratch_db[collection].find_one({"_id": first}) is None
    assert await scratch_db[collection].count_documents({}) == 1
