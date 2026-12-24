"""Feature tests for Admin Panel database-level inspection (GET /database)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, ClassVar

import httpx2
import pytest
from asgi_lifespan import LifespanManager
from pymongo import IndexModel
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document, View
from beanie._modes import Mode, RunMode
from beanie._rights import Right
from beanie._rights_patterns import Name
from beanie.platform.access import AccessRole, Collections, Principal
from beanie.platform.admin import AdminConfig, create_admin_app
from beanie.platform.admin._database_pages import (
    SERVER_STATUS_UNAVAILABLE,
    build_server_summary,
    format_bytes,
    format_uptime,
)
from tests.support.admin import KEY, OWNER, SERVER_SECRET
from tests.support.database import init_on, unique_database_name
from tests.support.servers import LOCALHOST, closed_dsn

pytestmark = pytest.mark.feature


class PublicProduct(Document):
    sku: str
    title: str
    price: int = 0

    class Settings:
        name = "public_products"
        indexes: ClassVar[list[Any]] = [
            IndexModel([("sku", 1)], unique=True, name="sku_unique_idx"),
        ]


class PublicOrder(Document):
    order_no: str
    status: str | None = None

    class Settings:
        name = "public_orders"
        indexes: ClassVar[list[Any]] = [
            IndexModel([("status", 1)], sparse=True, name="status_sparse_idx"),
        ]


class SecretAudit(Document):
    secret_code: str
    note: str = ""

    class Settings:
        name = "secret_audits"
        indexes: ClassVar[list[Any]] = [
            IndexModel(
                [("secret_code", 1)],
                unique=True,
                name="secret_code_unique_idx",
            ),
        ]


class EmptyCatalog(Document):
    label: str

    class Settings:
        name = "empty_catalog"


class PublicProductView(View):
    sku: str
    title: str

    class Settings:
        name = "public_products_view"
        source = PublicProduct
        pipeline: ClassVar[list[dict[str, Any]]] = [
            {"$project": {"sku": 1, "title": 1}},
        ]


MODELS: tuple[Any, ...] = (
    PublicProduct,
    PublicOrder,
    SecretAudit,
    EmptyCatalog,
    PublicProductView,
)


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[Any, ...]:
    await init_on(scratch_db, *MODELS)
    await PublicProduct.insert_many(
        [
            PublicProduct(sku="SKU-1", title="Widget", price=10),
            PublicProduct(sku="SKU-2", title="Gadget", price=25),
        ]
    )
    await PublicOrder.insert_one(PublicOrder(order_no="ORD-1", status="paid"))
    await SecretAudit.insert_one(
        SecretAudit(secret_code="TOP-SECRET-99", note="restricted")
    )
    return MODELS


async def test_database_page_renders_db_stats_server_status_collections_and_indexes(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    build_info = await scratch_db.command("buildInfo")
    server_version = str(build_info["version"])

    client = await make_client()

    home = await client.get("/")
    assert home.status_code == 200
    assert 'href="/database"' in home.text

    response = await client.get("/database")
    assert response.status_code == 200
    html = response.text

    # Database summary (dbStats)
    assert scratch_db.name in html
    assert "Database summary" in html
    assert "Data size" in html
    assert "Storage size" in html
    assert "Index size" in html

    # Server summary (serverStatus / buildInfo)
    assert "Server summary" in html
    assert server_version in html
    assert "Uptime" in html
    assert "Connections" in html

    # Per-collection stats (modeled collections + empty + view handled gracefully)
    assert "Collections" in html
    assert 'href="/c/public_products"' in html
    assert 'href="/c/public_orders"' in html
    assert 'href="/c/empty_catalog"' in html
    assert 'href="/c/public_products_view"' in html
    collections_section = html.split("<h2>Collections</h2>", 1)[1].split(
        "<h2>Cross-collection indexes</h2>", 1
    )[0]
    assert "_beanie_admin" not in collections_section
    assert 'href="/c/_beanie_admin"' not in html

    # Cross-collection index overview
    assert "Cross-collection indexes" in html
    assert "sku_unique_idx" in html
    assert "unique" in html
    assert "status_sparse_idx" in html
    assert "sparse" in html
    assert "_id_" in html


async def test_database_page_respects_rbac_and_hides_restricted_collections(
    make_embedded_client: Callable[..., Any],
) -> None:
    person = Principal(
        name=OWNER,
        user_id=OWNER,
        roles=(
            AccessRole(
                name="products-reader",
                mode=Mode.READ_ONLY,
                collections=Collections.SELECTED,
                select=(Name("public_products"),),
                rights=frozenset({Right.READ, Right.QUERY}),
            ),
        ),
    )
    client = await make_embedded_client(person=person)
    response = await client.get("/database")
    assert response.status_code == 200
    html = response.text

    assert "public_products" in html
    assert "sku_unique_idx" in html

    # Restricted collections and their indexes must never leak
    assert "secret_audits" not in html
    assert "secret_code_unique_idx" not in html
    assert "public_orders" not in html
    assert "status_sparse_idx" not in html


async def test_database_page_hides_collections_without_read_right(
    make_embedded_client: Callable[..., Any],
) -> None:
    person = Principal(
        name=OWNER,
        user_id=OWNER,
        roles=(
            AccessRole(
                name="mixed-reader",
                mode=Mode.FULL,
                collections=Collections.SELECTED,
                select=(Name("public_products"),),
                rights=frozenset({Right.READ}),
            ),
            AccessRole(
                name="create-only-secret",
                mode=Mode.FULL,
                collections=Collections.SELECTED,
                select=(Name("secret_audits"),),
                rights=frozenset({Right.CREATE}),
            ),
        ),
    )
    client = await make_embedded_client(person=person)
    response = await client.get("/database")
    assert response.status_code == 200
    html = response.text

    assert "public_products" in html
    assert "secret_audits" not in html
    assert "secret_code_unique_idx" not in html


async def test_database_page_rejects_unauthenticated_requests(
    make_client: Callable[..., Any],
) -> None:
    local_anon = await make_client(signed_in=False)
    local_reply = await local_anon.get("/database")
    assert local_reply.status_code == 401

    server_anon = await make_client(
        config=AdminConfig(
            run=RunMode.SERVER,
            secret=SERVER_SECRET,
            secure_cookies=False,
        ),
        signed_in=False,
    )
    server_reply = await server_anon.get("/database", follow_redirects=False)
    assert server_reply.status_code == 303
    assert "/login" in server_reply.headers["location"]


async def test_database_page_handles_unreachable_database() -> None:
    db_name = unique_database_name("db_inspect_unreachable")
    app = create_admin_app(
        AdminConfig(key=KEY, connect_timeout_ms=200),
        uri=closed_dsn(db_name, timeout_ms=200),
        database_name=db_name,
    )
    async with (
        LifespanManager(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url=f"http://{LOCALHOST}",
            headers={"Cookie": f"beanie_admin_0={KEY}"},
        ) as client,
    ):
        response = await client.get("/database")
    assert response.status_code == 503
    assert "cannot be reached" in response.text


def test_format_helpers_and_server_status_privilege_fallback() -> None:
    assert format_bytes(None) == "-"
    assert format_bytes(0) == "0 B"
    assert format_bytes(512) == "512 B"
    assert format_bytes(1536) == "1.50 KB"
    assert format_bytes(25 * 1024 * 1024) == "25.0 MB"

    assert format_uptime(None) == "-"
    assert format_uptime(45) == "45s"
    assert format_uptime(125) == "2m 5s"
    assert format_uptime(90061) == "1d 1h 1m"

    restricted = build_server_summary(None, {"version": "8.0.4"})
    assert restricted.version == "8.0.4"
    assert restricted.uptime is None
    assert restricted.connections_current is None
    assert restricted.memory_resident_mb is None
    assert restricted.status_note == SERVER_STATUS_UNAVAILABLE
    assert (
        restricted.status_note
        == "Unavailable (requires clusterMonitor / serverStatus privilege)"
    )
