"""Feature tests for ModelAdmin pages (sidebar, table, search, filters, schema) and collection type overrides."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

import pytest
from pydantic import BaseModel
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Name
from beanie.platform.access import AccessRole, Collections, Principal
from beanie.platform.admin import ModelAdmin
from tests.support.admin import SessionClient
from tests.support.database import init_on

pytestmark = pytest.mark.feature


class AddressPart(BaseModel):
    city: str


class Item(Document):
    name: str
    price: float
    kind: str
    secret_note: str = ""
    address: AddressPart | None = None

    class Settings:
        name = "items"


class Customer(Document):
    email: str

    class Settings:
        name = "customers"


MODELS: tuple[type[Document], ...] = (
    Customer,
    Item,
)


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    await init_on(scratch_db, *MODELS, skip_indexes=True)
    return MODELS


def _column_names(html: str) -> list[str]:
    return re.findall(
        r'<a class="sort" href="[^"]*">([^<]*?)(?: [^<]*)?</a>', html
    )


def _names_in_rows(html: str) -> list[str]:
    return re.findall(r'<a class="mono" href="[^"]*">([^<]*)</a>', html)


@pytest.fixture
async def world(
    scratch_db: AsyncDatabase[Any], make_embedded_client: Callable[..., Any]
) -> tuple[Callable[..., Any], type[ModelAdmin]]:
    await init_on(scratch_db, Item, Customer)
    rows = [
        {
            "name": "Anvil",
            "price": 30.0,
            "kind": "tool",
            "address": {"city": "Oslo"},
        },
        {
            "name": "Hammer",
            "price": 12.5,
            "kind": "tool",
            "address": {"city": "Rome"},
        },
        {
            "name": "Apple",
            "price": 1.0,
            "kind": "food",
            "address": {"city": "Oslo"},
        },
        {
            "name": "Bread",
            "price": 2.0,
            "kind": "food",
            "address": {"city": "Rome"},
        },
        {
            "name": "Chisel",
            "price": 8.0,
            "kind": "tool",
            "address": {"city": "Oslo"},
        },
    ]
    await scratch_db["items"].insert_many(rows)
    await scratch_db["customers"].insert_one({"email": "a@b.c"})
    await scratch_db["leftover"].insert_one({"code": 1})

    class ItemAdmin(ModelAdmin):
        model_label = "Goods"
        group = "Shop"
        list_display = [Item.name, Item.price, Item.address.city]
        list_display_links = [Item.name]
        ordering = [-Item.price]
        search_fields = [Item.name]
        list_filter = [Item.kind]
        list_per_page = 3

    class CustomerAdmin(ModelAdmin):
        hidden = True

    async def start(
        registry: dict[Any, Any] | None = None, **options: Any
    ) -> SessionClient:
        return await make_embedded_client(
            models=[Item, Customer],
            registry=registry
            if registry is not None
            else {Item: ItemAdmin, Customer: CustomerAdmin},
            **options,
        )

    return start, ItemAdmin


async def test_the_side_list_uses_labels_groups_and_leaves_hidden_ones_out(
    world: tuple[Callable[..., Any], type[ModelAdmin]],
) -> None:
    start, _ = world
    client = await start()
    page = (await client.get("/")).text
    assert "Shop" in page
    assert "Goods" in page
    assert "Other collections" not in page
    assert 'href="/c/leftover"' not in page
    assert (await client.get("/c/leftover")).status_code == 404
    assert 'href="/c/customers"' not in page
    assert (await client.get("/c/customers")).status_code == 200


async def test_the_table_has_the_columns_and_the_order_of_the_admin(
    world: tuple[Callable[..., Any], type[ModelAdmin]],
) -> None:
    start, _ = world
    client = await start()
    html = (await client.get("/c/items?view=table")).text
    assert _column_names(html)[:3] == ["name", "price", "address.city"]
    assert _names_in_rows(html) == ["Anvil", "Hammer", "Chisel"]


async def test_only_the_links_columns_link_to_the_document(
    world: tuple[Callable[..., Any], type[ModelAdmin]],
) -> None:
    start, _ = world
    client = await start()
    html = (await client.get("/c/items?view=table")).text
    assert len(_names_in_rows(html)) == 3
    assert html.count('class="mono" href') == 3


async def test_the_page_size_comes_from_the_admin_and_pages_continue(
    world: tuple[Callable[..., Any], type[ModelAdmin]],
) -> None:
    start, _ = world
    client = await start()
    first = (await client.get("/c/items?view=table")).text
    assert len(_names_in_rows(first)) == 3
    assert "page=2" in first
    second = (await client.get("/c/items?page=2&view=table")).text
    assert _names_in_rows(second) == ["Bread", "Apple"]


async def test_the_search_looks_in_the_search_fields_in_any_letter_case(
    world: tuple[Callable[..., Any], type[ModelAdmin]],
) -> None:
    start, _ = world
    client = await start()
    html = (await client.get("/c/items?q=HAM&view=table")).text
    assert _names_in_rows(html) == ["Hammer"]
    assert 'name="q"' in html


async def test_the_search_text_is_text_not_a_pattern(
    world: tuple[Callable[..., Any], type[ModelAdmin]],
) -> None:
    start, _ = world
    client = await start()
    html = (await client.get("/c/items?q=.*")).text
    assert _names_in_rows(html) == []


async def test_quick_filters_show_common_values_that_filter(
    world: tuple[Callable[..., Any], type[ModelAdmin]],
) -> None:
    start, _ = world
    client = await start()
    html = (await client.get("/c/items?view=table")).text
    assert "food" in html
    assert "tool" in html
    link = re.search(r'href="([^"]*kind%7Cis%7Ctool[^"]*)"', html)
    assert link is not None
    filtered = (await client.get(link.group(1).replace("&amp;", "&"))).text
    assert _names_in_rows(filtered) == ["Anvil", "Hammer", "Chisel"]


async def test_the_filter_of_the_user_narrows_the_table(
    world: tuple[Callable[..., Any], type[ModelAdmin]],
) -> None:
    start, _ = world
    client = await start()
    html = (await client.get("/c/items?f=kind|is|food&view=table")).text
    assert _names_in_rows(html) == ["Bread", "Apple"]


async def test_a_collection_without_a_model_is_not_shown(
    world: tuple[Callable[..., Any], type[ModelAdmin]],
) -> None:
    start, _ = world
    client = await start()
    assert (await client.get("/c/leftover?view=table")).status_code == 404


async def test_the_schema_page_says_the_fields_come_from_the_model(
    world: tuple[Callable[..., Any], type[ModelAdmin]],
) -> None:
    start, _ = world
    client = await start()
    html = (await client.get("/c/items/schema")).text
    assert "secret_note" in html
    assert "price" in html


async def test_a_role_without_the_collection_hides_and_refuses_it(
    world: tuple[Callable[..., Any], type[ModelAdmin]],
) -> None:
    start, _ = world
    client = await start(
        person=Principal(
            name="ann",
            user_id="ann",
            roles=(
                AccessRole(
                    name="without-items",
                    mode=Mode.READ_ONLY,
                    collections=Collections.ALL,
                    exclude=(Name("items"),),
                    rights={Right.READ, Right.QUERY},
                ),
            ),
        )
    )
    assert 'href="/c/items"' not in (await client.get("/")).text
    assert (await client.get("/c/items")).status_code == 404


async def test_the_models_do_not_widen_what_the_database_user_may_see(
    world: tuple[Callable[..., Any], type[ModelAdmin]],
) -> None:
    start, _ = world
    client = await start()
    assert "/c/_beanie_admin" not in (await client.get("/")).text
    assert (await client.get("/c/_beanie_admin")).status_code == 404


# ------------------------------------------------------- declared field types


class Part(Document):
    code: int
    name: str

    class Settings:
        name = "parts"


@pytest.fixture
async def codes(scratch_db: AsyncDatabase[Any]) -> AsyncDatabase[Any]:
    await init_on(scratch_db, Part, skip_indexes=True)
    await scratch_db["parts"].insert_many(
        [{"code": "7", "name": "text seven"}, {"code": 7, "name": "int seven"}]
    )
    return scratch_db


async def test_the_value_of_a_filter_takes_the_type_the_model_declares(
    make_client: Callable[..., Any], codes: AsyncDatabase[Any]
) -> None:
    client = await make_client(models=[Part])
    page = (
        await client.get("/c/parts", params={"f": "code|is|7", "view": "list"})
    ).text
    assert sorted(set(re.findall(r"(text seven|int seven)", page))) == [
        "int seven"
    ]
