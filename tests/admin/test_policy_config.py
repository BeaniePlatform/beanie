"""Feature tests for AdminConfig policy: allow/deny lists, limits, hidden service collections, and validation."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from pydantic import ConfigDict, ValidationError
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Name, Prefix
from beanie.platform.access import AccessRole, Collections, Principal
from beanie.platform.admin import AdminConfig, create_admin_app
from beanie.platform.mcp._toolbox import Toolbox
from tests.support.admin import KEY
from tests.support.database import init_on

pytestmark = pytest.mark.feature


class NotesRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "notes"


class OrdersRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "orders"


class PaymentsRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "payments"


MODELS: tuple[type[Document], ...] = (
    NotesRow,
    OrdersRow,
    PaymentsRow,
)


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    await init_on(scratch_db, *MODELS, skip_indexes=True)
    return MODELS


@pytest.fixture
async def world(scratch_db: AsyncDatabase[Any]) -> AsyncDatabase[Any]:
    await scratch_db["orders"].insert_many(
        [
            {"_id": f"o{n:02d}", "status": "paid", "token": "a@b.test"}
            for n in range(30)
        ]
    )
    await scratch_db["payments"].insert_many(
        [{"_id": f"p{n}", "card": "4111"} for n in range(3)]
    )
    await scratch_db["notes"].insert_one({"_id": "n1", "text": "hello"})
    return scratch_db


def config(**changes: Any) -> AdminConfig:
    return AdminConfig(key=KEY, **changes)


# ----------------------------------------------------------- hide collections


async def test_deny_hides_a_collection_everywhere(
    world: AsyncDatabase[Any], make_client: Callable[..., Any]
) -> None:
    client = await make_client(config(exclude_names=("payments",)))
    home = await client.get("/")
    assert "orders" in home.text
    assert "payments" not in home.text
    assert (await client.get("/c/payments")).status_code in (403, 404)
    assert (await client.get("/c/payments/d/p0")).status_code in (403, 404)
    assert (await client.get("/c/payments?view=table")).status_code in (
        403,
        404,
    )


async def test_deny_takes_globs(
    world: AsyncDatabase[Any], make_client: Callable[..., Any]
) -> None:
    client = await make_client(config(exclude_prefixes=("pay", "no")))
    home = await client.get("/")
    assert "orders" in home.text
    assert "payments" not in home.text
    assert "notes" not in home.text


async def test_allow_shows_only_these(
    world: AsyncDatabase[Any], make_client: Callable[..., Any]
) -> None:
    client = await make_client(config(select_names=("orders",)))
    home = await client.get("/")
    assert "orders" in home.text
    assert "payments" not in home.text
    assert "notes" not in home.text
    assert (await client.get("/c/notes")).status_code in (403, 404)


async def test_deny_wins_over_allow(
    world: AsyncDatabase[Any], make_client: Callable[..., Any]
) -> None:
    client = await make_client(
        config(select_prefixes=("o", "n"), exclude_names=("notes",))
    )
    home = await client.get("/")
    assert "orders" in home.text
    assert "notes" not in home.text


async def test_a_denied_collection_cannot_be_reached_from_a_query(
    world: AsyncDatabase[Any], make_client: Callable[..., Any]
) -> None:
    client = await make_client(config(exclude_names=("payments",)))
    query = '{"collection": "payments", "pipeline": []}'
    page = await client.get("/query", params={"q": query})
    assert page.status_code == 400
    assert "4111" not in page.text
    assert "notice-danger" in page.text


async def test_a_denied_collection_cannot_be_exported(
    world: AsyncDatabase[Any], make_client: Callable[..., Any]
) -> None:
    client = await make_client(config(exclude_names=("payments",)))
    response = await client.get("/c/payments/export")
    assert response.status_code in (400, 403, 404)
    assert "4111" not in response.text


# ---------------------------------------------------------------------- limits


async def test_max_limit_caps_the_page(
    world: AsyncDatabase[Any], make_client: Callable[..., Any]
) -> None:
    client = await make_client(config(max_limit=5, default_limit=2))
    page = await client.get("/c/orders", params={"size": 100})
    assert page.status_code == 200
    ids = [f"o{n:02d}" for n in range(30)]
    shown = [i for i in ids if f"/d/{i}" in page.text]
    assert len(shown) == 5


async def test_max_limit_caps_the_export(
    world: AsyncDatabase[Any], make_client: Callable[..., Any]
) -> None:
    client = await make_client(config(max_limit=7, default_limit=2))
    response = await client.get("/c/orders/export", params={"format": "csv"})
    assert response.status_code == 200
    assert len(response.text.strip().splitlines()) == 1 + 7
    assert response.headers["x-export-truncated"] == "true"


async def test_max_limit_caps_a_query(
    world: AsyncDatabase[Any], make_client: Callable[..., Any]
) -> None:
    client = await make_client(config(max_limit=4, default_limit=2))
    query = '{"collection": "orders", "pipeline": [], "limit": 100}'
    page = await client.get("/query", params={"q": query})
    assert page.status_code == 200
    assert sum(f">o{n:02d}<" in page.text for n in range(30)) == 4


async def test_default_limit_is_the_size_of_a_query_without_a_limit(
    world: AsyncDatabase[Any], make_client: Callable[..., Any]
) -> None:
    client = await make_client(config(max_limit=10, default_limit=3))
    query = '{"collection": "orders", "pipeline": []}'
    page = await client.get("/query", params={"q": query})
    assert page.status_code == 200
    assert sum(f"o{n:02d}" in page.text for n in range(30)) == 3


async def test_the_fixed_reads_of_the_panel_fit_a_small_max_limit(
    world: AsyncDatabase[Any], make_client: Callable[..., Any]
) -> None:
    client = await make_client(config(max_limit=3, default_limit=3))
    for path in (
        "/c/orders",
        "/c/orders?view=table",
        "/c/orders/schema",
        "/c/orders/indexes",
        "/c/orders/stats",
        "/c/orders/stats?field=status",
    ):
        page = await client.get(path)
        assert page.status_code == 200, path
        assert "was reduced to the maximum" not in page.text, path


async def test_max_time_and_scan_limits_reach_the_policy(
    world: AsyncDatabase[Any], make_client: Callable[..., Any]
) -> None:
    client = await make_client(config(max_time_ms=1234, max_scan_docs=500))
    state = client.app.state.admin
    policy = state._policy(None)
    assert policy.max_time_ms == 1234
    assert policy.max_scan_docs == 500
    assert policy.scan_warn_docs == 500


async def test_a_query_that_reads_too_much_is_refused(
    world: AsyncDatabase[Any], make_client: Callable[..., Any]
) -> None:
    client = await make_client(config(max_scan_docs=5))
    query = '{"collection": "orders", "pipeline": [{"$match": {"status": "paid"}}]}'
    page = await client.get("/query", params={"q": query})
    assert page.status_code == 400
    assert "o01" not in page.text
    assert "notice-danger" in page.text


# ------------------------------------------------------------------ what stays


async def test_the_service_collection_stays_hidden(
    world: AsyncDatabase[Any], make_client: Callable[..., Any]
) -> None:
    client = await make_client(config(exclude_names=("payments",)))
    state = client.app.state.admin
    deny = state._policy(None).collections_deny
    assert Prefix("system.") in deny
    assert Name("payments") in deny
    policy = state._policy(None)
    service = config().service_collection
    for name in (
        service,
        f"{service}_notebooks",
        f"{service}_roles_guard",
        f"{service}_any_later_collection",
    ):
        assert not policy.collection_allowed(name), name
    for name in ("orders", f"my{service}", f"orders{service}x"):
        assert policy.collection_allowed(name), name


async def test_without_settings_the_panel_behaves_as_before(
    world: AsyncDatabase[Any], make_client: Callable[..., Any]
) -> None:
    client = await make_client()
    policy = client.app.state.admin._policy(None)
    assert policy.collections_allow is None
    assert (policy.default_limit, policy.max_limit) == (20, 200)
    assert policy.max_time_ms == 10_000
    assert policy.max_scan_docs is None


async def test_a_role_only_adds_to_the_settings(
    world: AsyncDatabase[Any], make_client: Callable[..., Any]
) -> None:
    client = await make_client(
        config(select_names=("orders", "notes"), exclude_names=("notes",))
    )
    state = client.app.state.admin
    role = Principal(
        name="ann",
        roles=(
            AccessRole(
                name="reader",
                mode=Mode.READ_ONLY,
                collections=Collections.SELECTED,
                select=(Name("orders"), Name("payments")),
                exclude=(Name("orders_old"),),
                rights={Right.READ, Right.QUERY},
            ),
        ),
    )
    policy = state._policy(role)
    assert policy.collection_allowed("orders") is True
    assert policy.collection_allowed("notes") is False
    assert policy.collection_allowed("payments") is False
    assert policy.collection_allowed("orders_old") is False
    assert (policy.max_limit, policy.default_limit) == (200, 20)


# ----------------------------------------------------------- checks of values


def test_the_default_limit_cannot_exceed_the_maximum(
    scratch_db: AsyncDatabase[Any],
) -> None:
    with pytest.raises(ValueError, match="default_limit"):
        create_admin_app(
            AdminConfig(key=KEY, default_limit=50, max_limit=10),
            database=scratch_db,
        )


def test_a_limit_must_be_positive(scratch_db: AsyncDatabase[Any]) -> None:
    with pytest.raises(ValueError, match="max_limit"):
        create_admin_app(
            AdminConfig(key=KEY, max_limit=0), database=scratch_db
        )


async def test_the_assistant_tools_follow_the_policy(
    world: AsyncDatabase[Any], make_client: Callable[..., Any]
) -> None:
    client = await make_client(
        config(exclude_names=("payments",), max_limit=4, default_limit=2)
    )
    service = await client.app.state.admin.ensure(None)
    box = Toolbox(service)
    hidden = await box.call(
        "query", {"collection": "payments", "pipeline": []}
    )
    assert hidden["ok"] is False
    assert "payments" in hidden["error"]
    shown = await box.call(
        "query", {"collection": "orders", "pipeline": [], "limit": 100}
    )
    assert shown["ok"] is True
    assert len(shown["documents"]) == 4


async def test_the_selector_without_sensitive_data_reaches_no_collection_without_a_model(
    world: AsyncDatabase[Any], make_client: Callable[..., Any]
) -> None:
    client = await make_client(models=())
    state = client.app.state.admin
    principal = Principal(
        name="u",
        roles=(
            AccessRole(
                name="open",
                mode=Mode.FULL,
                collections=Collections.NON_SENSITIVE,
                rights={Right.READ},
            ),
        ),
    )
    policy = state._policy(principal)
    assert state.non_sensitive() == frozenset()
    assert policy.rights_of("orders") == frozenset()


@pytest.mark.parametrize("name", ["", "a", "ab"])
def test_a_service_collection_name_under_three_characters_is_refused(
    name: str,
) -> None:
    with pytest.raises(ValidationError) as caught:
        AdminConfig(service_collection=name)
    assert caught.value.errors()[0]["loc"] == ("service_collection",)


def test_a_service_collection_name_of_three_characters_is_allowed() -> None:
    assert AdminConfig(service_collection="abc").service_collection == "abc"
