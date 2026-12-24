"""Feature tests for the admin shell: top bar, jump search, side list counts, saved queries, and shipped fonts."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from importlib import resources
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import pytest
from bson import ObjectId
from pydantic import ConfigDict
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie.platform.access._journal import journal_collection
from beanie.platform.admin._security import csrf_token
from beanie.platform.admin._shell import hostport
from tests.support.admin import KEY, AdminClient
from tests.support.database import init_on, server_dsn

pytestmark = pytest.mark.feature


class CustomersRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "customers"


class OrderItemsRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "order_items"


class OrdersRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "orders"


MODELS: tuple[type[Document], ...] = (
    CustomersRow,
    OrderItemsRow,
    OrdersRow,
)


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    await init_on(scratch_db, *MODELS, skip_indexes=True)
    return MODELS


PACKAGE = resources.files("beanie.platform.admin")


@pytest.fixture
async def shop(
    scratch_db: AsyncDatabase[Any], make_client: Callable[..., Any]
) -> tuple[AdminClient, AsyncDatabase[Any]]:
    await scratch_db["orders"].insert_many(
        [{"n": i, "status": "paid"} for i in range(5)]
    )
    await scratch_db["customers"].insert_many(
        [{"name": f"c{i}"} for i in range(3)]
    )
    dsn = server_dsn()
    # Embed dummy credentials in a copy of the DSN to verify the top bar strips them
    client = await make_client(
        uri=dsn,
        database_name=scratch_db.name,
    )
    return client, scratch_db


async def test_top_bar_shows_database_host_and_never_credentials(
    scratch_db: AsyncDatabase[Any], make_client: Callable[..., Any]
) -> None:
    await scratch_db["orders"].insert_one({"n": 1})
    dsn = server_dsn()
    parts = urlsplit(dsn)
    with_login = urlunsplit(
        parts._replace(netloc=f"user:hunter2@{parts.netloc}")
    )
    client = await make_client(uri=with_login, database_name=scratch_db.name)
    page = (await client.get("/c/orders")).text
    expected_host = hostport(dsn)
    assert expected_host is not None
    assert expected_host in page
    assert "hunter2" not in page
    assert "user:" not in page


async def test_top_bar_has_jump_search_with_slash_shortcut(
    shop: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, _ = shop
    page = (await client.get("/c/orders")).text
    assert 'placeholder="Jump to a collection or paste a document id"' in page
    assert 'action="/jump"' in page
    assert 'name="go"' in page
    assert 'class="search-key"' in page


async def test_side_list_shows_count_for_every_collection(
    shop: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, _ = shop
    page = (await client.get("/")).text
    nav = page.split('aria-label="Collections"')[1].split("</nav>")[0]
    assert re.search(
        r'<span class="nav-name">orders</span>\s*<span class="nav-count"[^>]*>5</span>',
        nav,
    )
    assert re.search(
        r'<span class="nav-name">customers</span>\s*<span class="nav-count"[^>]*>3</span>',
        nav,
    )


async def test_saved_queries_appear_in_side_list_and_hide_heading_when_empty(
    shop: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, _ = shop
    assert "Saved queries" not in (await client.get("/")).text
    saved = await client.post(
        "/c/orders/query/save",
        data={
            "q": '{"collection": "orders", "pipeline": [{"$count": "n"}]}',
            "name": "count_all",
        },
        headers={"X-CSRF-Token": csrf_token(KEY)},
    )
    assert saved.status_code == 303
    page = (await client.get("/c/customers")).text
    assert "Saved queries" in page
    assert 'href="/c/orders/query?use=count_all"' in page


async def test_hidden_service_collection_note_updates_after_first_edit(
    shop: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, db = shop
    page = (await client.get("/c/orders")).text
    assert "_beanie_admin" in page
    assert "is hidden" in page
    assert "first edit" in page
    await db[journal_collection("_beanie_admin")].insert_one(
        {"security": False}
    )
    page = (await client.get("/c/orders")).text
    assert "is hidden" in page
    assert "first edit" not in page
    assert "edit log" in page


async def test_jump_by_exact_name_and_unique_prefix(
    shop: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, _ = shop
    for query in ("orders", "ORDERS", " orders "):
        response = await client.get("/jump", params={"go": query})
        assert response.status_code == 303
        assert response.headers["location"] == "/c/orders"

    prefix = await client.get("/jump", params={"go": "cust"})
    assert prefix.status_code == 303
    assert prefix.headers["location"] == "/c/customers"


async def test_jump_ambiguous_prefix_lists_matching_collections(
    scratch_db: AsyncDatabase[Any], make_client: Callable[..., Any]
) -> None:
    await scratch_db["orders"].insert_one({"x": 1})
    await scratch_db["order_items"].insert_one({"x": 1})
    client = await make_client()
    response = await client.get("/jump", params={"go": "ord"})
    assert response.status_code == 200
    assert 'href="/c/orders"' in response.text
    assert 'href="/c/order_items"' in response.text


async def test_jump_by_document_id_and_missing_or_empty_query(
    shop: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, db = shop
    found = ObjectId()
    await db["customers"].insert_one({"_id": found, "name": "Ann"})
    by_id = await client.get("/jump", params={"go": str(found)})
    assert by_id.status_code == 303
    assert by_id.headers["location"] == f"/c/customers/d/{found}"

    for missing_q in ("zzz", str(ObjectId())):
        missing = await client.get("/jump", params={"go": missing_q})
        assert missing.status_code == 404
        assert "orders" in missing.text
    assert "Nothing" in (await client.get("/jump", params={"go": "zzz"})).text

    empty = await client.get("/jump", params={"go": "  "})
    assert empty.status_code == 303
    assert empty.headers["location"] == "/"


async def test_jump_requires_authentication(
    make_client: Callable[..., Any],
) -> None:
    client = await make_client(signed_in=False)
    assert (
        await client.get("/jump", params={"go": "orders"})
    ).status_code == 401


def test_fonts_and_licences_ship_with_package_and_css_uses_only_local_assets() -> (
    None
):
    for name in (
        "static/fonts/inter-latin.woff2",
        "static/fonts/jetbrains-mono-latin.woff2",
    ):
        data = (PACKAGE / name).read_bytes()
        assert data[:4] == b"wOF2", name
    for name, holder in (
        ("Inter-OFL.txt", "Inter Project Authors"),
        ("JetBrainsMono-OFL.txt", "JetBrains Mono Project Authors"),
    ):
        licence = (PACKAGE / "static/fonts" / name).read_text(encoding="utf-8")
        assert holder in licence
        assert "SIL OPEN FONT LICENSE" in licence.upper()

    css = (PACKAGE / "static/admin.css").read_text(encoding="utf-8")
    assert css.count("@font-face") >= 2
    assert "fonts/inter-latin.woff2" in css
    assert "fonts/jetbrains-mono-latin.woff2" in css
    assert "googleapis" not in css
    assert "http://" not in css
    assert "https://" not in css


async def test_fonts_are_served_under_csp(
    shop: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, _ = shop
    response = await client.get("/static/fonts/inter-latin.woff2")
    assert response.status_code == 200
    assert response.content[:4] == b"wOF2"
    csp = response.headers["content-security-policy"]
    assert "font-src" not in csp or "'self'" in csp
    assert "default-src 'self'" in csp


async def test_static_assets_carry_deterministic_content_hash_query_param(
    shop: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, _ = shop
    html = (await client.get("/")).text
    for name in ("admin.css", "theme.js", "admin.js", "inline.js"):
        digest = hashlib.sha256(
            (PACKAGE / "static" / name).read_bytes()
        ).hexdigest()[:8]
        assert f"/static/{name}?v={digest}" in html
