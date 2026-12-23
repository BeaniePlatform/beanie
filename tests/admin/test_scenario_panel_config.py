"""Starting a panel with options that are wrong, doubled or wider than the models."""

from __future__ import annotations

import datetime as dt
import functools
import logging
import re
from typing import Any

import pytest
from pydantic import BaseModel
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie.actions import Delete, before_event
from beanie.exceptions import AccessError, ModelAdminError
from beanie.fields import Link
from beanie.platform.access._collection_rules import CollectionRules
from beanie.platform.admin import AdminConfig, ModelAdmin, create_admin_app
from tests.support.admin import KEY, open_admin_client
from tests.support.admin_flow import TOKEN, notice_of
from tests.support.database import init_on

pytestmark = pytest.mark.scenario

HOOKED: list[str] = []


class Place(BaseModel):
    city: str
    street: str = ""


class Gadget(Document):
    name: str
    price: float
    place: Place | None = None

    class Settings:
        name = "pc_gadgets"


class Stock(Document):
    title: str

    class Settings:
        name = "pc_stock"
        use_soft_delete = True

    @before_event(Delete)
    def on_delete(self) -> None:
        HOOKED.append(self.title)


class Note(Document):
    text: str

    class Settings:
        name = "pc_notes"


class Maker(Document):
    surname: str
    first: str = ""

    class Settings:
        name = "pc_makers"


class Product(Document):
    name: str
    price: float
    kind: str
    note: str = ""
    secret_note: str = ""
    maker: Link[Maker] | None = None
    place: Place | None = None

    class Settings:
        name = "pc_products"
        use_state_management = True


class Drawer(Document):
    code: str

    class Settings:
        name = "pc_drawers"


class DrawerAdmin(ModelAdmin):
    hidden = True


class StockAdmin(ModelAdmin):
    run_hooks = True


def _plain_action(context: Any) -> str:
    """Do nothing."""
    return "done"


def _same_name_model(collection: str) -> type[Document]:
    class Twin(Document):
        label: str = ""

        class Settings:
            name = collection

    return Twin


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    models: tuple[type[Document], ...] = (
        Gadget,
        Stock,
        Note,
        Maker,
        Product,
        Drawer,
    )
    await init_on(scratch_db, *models)
    return models


def _start(
    db: AsyncDatabase[Any],
    admin: type[ModelAdmin],
    models: list[type[Document]] | None = None,
) -> Any:
    return create_admin_app(
        AdminConfig(key=KEY),
        database=db,
        models=models or [Gadget],
        registry={(models or [Gadget])[0]: admin},
    )


def test_adm_47_every_wrong_model_admin_stops_the_start_with_a_hint(
    scratch_db: AsyncDatabase[Any], admin_models: tuple[type[Document], ...]
) -> None:
    class Typo(ModelAdmin):
        list_dispaly = [Gadget.name]

    class Helper(ModelAdmin):
        def helper(self) -> int:
            return 1

    class Ghost(ModelAdmin):
        list_display = ["nme"]

    class Nested(ModelAdmin):
        exclude = ["place.city"]

    class Order(ModelAdmin):
        ordering = [("price", "up")]

    class Sets(ModelAdmin):
        fieldsets: Any = [("Main", {"fields": ["name"], "extra": 1})]

    class Lambda(ModelAdmin):
        actions = [lambda context: "x"]

    class Partial(ModelAdmin):
        actions = [functools.partial(_plain_action)]

    class Twice(ModelAdmin):
        actions = [_plain_action, _plain_action]

    options = (
        "actions, document_label, exclude, fields, fieldsets, group, hidden, "
        "history_ttl, list_display, list_display_links, list_filter, "
        "list_per_page, model_label, ordering, run_hooks, search_fields."
    )
    expected: list[tuple[type[ModelAdmin], str, str]] = [
        (
            Typo,
            "Typo: 'list_dispaly' is not an option of ModelAdmin",
            f"Use one of: {options}",
        ),
        (
            Helper,
            "Helper: 'helper' is not an option of ModelAdmin",
            f"Use one of: {options}",
        ),
        (
            Ghost,
            "Ghost.list_display: 'nme' is not a field of Gadget; did you mean 'name'?",
            "Use one of the fields of the model.",
        ),
        (
            Nested,
            "Nested.exclude: 'place.city' is inside the field 'place', not a field of its own",
            "Name the whole top level field ('place'): a form locks a field, or leaves it out, as a whole.",
        ),
        (
            Order,
            "Order.ordering: a sort tuple is (field, direction) with a direction of 1 or -1, got ('price', 'up')",
            "Use 1 for ascending or -1 for descending: ('price', -1).",
        ),
        (
            Sets,
            "Sets.fieldsets: 'extra' is not an option of a fieldset",
            'A fieldset is (heading, {"fields": [...]}); name the fields under the key `fields`.',
        ),
        (
            Lambda,
            "Lambda.actions: the function '<lambda>' has no usable name",
            "Use a def with a name, not a lambda.",
        ),
        (
            Partial,
            "Partial.actions: functools.partial(",
            "Give a def or async def function; wrap a partial in a def.",
        ),
        (
            Twice,
            "Twice.actions: two actions are named '_plain_action'",
            "Give each action its own function name.",
        ),
    ]
    for admin, message, hint in expected:
        with pytest.raises(ModelAdminError) as refused:
            _start(scratch_db, admin)
        assert str(refused.value).startswith(message), (admin, refused.value)
        assert refused.value.beanie_hint == hint, admin

    with pytest.raises(ModelAdminError) as twins:
        create_admin_app(
            AdminConfig(key=KEY),
            database=scratch_db,
            models=[
                _same_name_model("pc_twin_a"),
                _same_name_model("pc_twin_b"),
            ],
        )
    assert "Twin" in str(twins.value)
    assert twins.value.beanie_hint == "Give the classes different names."


async def test_adm_49_a_run_hooks_switch_set_twice_stops_the_start_and_a_bulk_delete_runs_the_hooks(
    scratch_db: AsyncDatabase[Any], admin_models: tuple[type[Document], ...]
) -> None:
    with pytest.raises(AccessError) as twice:
        create_admin_app(
            AdminConfig(
                key=KEY,
                collections={"pc_stock": CollectionRules(run_hooks=True)},
            ),
            database=scratch_db,
            models=[Stock],
            registry={Stock: StockAdmin},
        )
    assert "pc_stock: run_hooks is set in the code and in the config" in str(
        twice.value
    )
    assert twice.value.beanie_hint is not None
    assert "run_hooks" in twice.value.beanie_hint

    await scratch_db["pc_stock"].insert_many(
        [{"title": f"stock {i}"} for i in range(3)]
    )
    HOOKED.clear()
    async with open_admin_client(
        scratch_db,
        AdminConfig(key=KEY),
        models=[Stock],
        registry={Stock: StockAdmin},
    ) as client:
        deleted = await client.post(
            "/c/pc_stock/delete",
            data={
                "f": "title|contains|stock",
                "confirm_count": "3",
                "expected_live": "3",
            },
            headers=TOKEN,
        )
    assert deleted.status_code == 303
    assert sorted(HOOKED) == ["stock 0", "stock 1", "stock 2"]
    assert (
        await scratch_db["pc_stock"].count_documents({"_deleted_at": None})
        == 0
    )


async def test_adm_51_only_modeled_collections_are_served_and_a_scan_over_the_cap_is_refused(
    scratch_db: AsyncDatabase[Any],
    admin_models: tuple[type[Document], ...],
    caplog: pytest.LogCaptureFixture,
) -> None:
    await scratch_db["scratch_raw"].insert_one({"code": 1})
    await scratch_db["pc_notes"].insert_many(
        [{"text": f"note {i}", "state": "open"} for i in range(30)]
    )
    config = AdminConfig(
        key=KEY,
        max_time_ms=2000,
        max_scan_docs=5,
        max_affected=10,
        allow_hard_delete=False,
    )
    with caplog.at_level(logging.WARNING):
        async with open_admin_client(
            scratch_db, config, models=[Note]
        ) as client:
            await client.get("/")
            for path in (
                "/c/scratch_raw",
                "/c/_beanie_admin",
                "/c/system.views",
            ):
                assert (await client.get(path)).status_code == 404, path
            home = await client.get("/")
            assert "/c/scratch_raw" not in home.text
            assert "/c/pc_notes" in home.text
            scan = await client.get(
                "/query",
                params={
                    "q": '{"collection": "pc_notes", "pipeline": [{"$match": {"state": "open"}}]}'
                },
            )
    warned = [
        record.getMessage()
        for record in caplog.records
        if record.levelno == logging.WARNING
        and "scratch_raw" in record.getMessage()
    ]
    assert len(warned) == 1
    assert "collections without a model are not shown" in warned[0]
    assert "scratch_raw" in warned[0]
    assert scan.status_code == 400
    assert "note 29" not in scan.text
    assert "notice-danger" in scan.text
    assert notice_of(scan.text).strip() == (
        "the query reads all 30 documents of 'pc_notes', more than the 5 this "
        "policy allows for a full scan. Filter on an indexed field first "
        "(_id_), or sample the data."
    )


async def test_adm_46_every_model_admin_option_shapes_the_pages(
    scratch_db: AsyncDatabase[Any], admin_models: tuple[type[Document], ...]
) -> None:
    class MakerAdmin(ModelAdmin):
        document_label = "surname"

    class ProductAdmin(ModelAdmin):
        model_label = "Goods"
        group = "Shop"
        list_display = ["name", "price", "place.city"]
        list_display_links = ["name"]
        ordering = ["-price"]
        search_fields = ["name"]
        list_filter = ["kind"]
        list_per_page = 3
        fields = ["name", "price", "kind", "note", "secret_note"]
        exclude = ["secret_note"]
        fieldsets = [
            ("Main", {"fields": ["kind", "name"]}),
            ("Money", {"fields": ["price"]}),
        ]
        history_ttl = dt.timedelta(days=30)

    ada = (
        await scratch_db["pc_makers"].insert_one({"surname": "Berg"})
    ).inserted_id
    rows = [
        ("Anvil", 30.0, "tool", "Oslo"),
        ("Hammer", 12.5, "tool", "Rome"),
        ("Apple", 1.0, "food", "Oslo"),
        ("Bread", 2.0, "food", "Rome"),
        ("Chisel", 8.0, "tool", "Oslo"),
    ]
    await scratch_db["pc_products"].insert_many(
        [
            {
                "name": name,
                "price": price,
                "kind": kind,
                "note": "n",
                "secret_note": "hush",
                "place": {"city": city},
                "maker": {"$ref": "pc_makers", "$id": ada},
            }
            for name, price, kind, city in rows
        ]
    )
    async with open_admin_client(
        scratch_db,
        AdminConfig(key=KEY),
        models=[Maker, Product, Drawer],
        registry={
            Maker: MakerAdmin,
            Product: ProductAdmin,
            Drawer: DrawerAdmin,
        },
    ) as client:
        home = (await client.get("/")).text
        assert "Shop" in home
        assert "Goods" in home
        assert 'href="/c/pc_products"' in home
        assert 'href="/c/pc_drawers"' not in home
        assert (await client.get("/c/pc_drawers")).status_code == 200

        table = (await client.get("/c/pc_products?view=table")).text
        columns = re.findall(
            r'<a class="sort" href="[^"]*">([^<]*?)(?: [^<]*)?</a>', table
        )
        assert columns[:3] == ["name", "price", "place.city"]
        shown = re.findall(r'<a class="mono" href="[^"]*">([^<]*)</a>', table)
        assert shown == ["Anvil", "Hammer", "Chisel"]
        assert table.count('class="mono" href') == 3
        assert "page=2" in table
        second = (await client.get("/c/pc_products?view=table&page=2")).text
        assert re.findall(
            r'<a class="mono" href="[^"]*">([^<]*)</a>', second
        ) == ["Bread", "Apple"]

        searched = (await client.get("/c/pc_products?q=HAM&view=table")).text
        assert re.findall(
            r'<a class="mono" href="[^"]*">([^<]*)</a>', searched
        ) == ["Hammer"]
        link = re.search(r'href="([^"]*kind%7Cis%7Cfood[^"]*)"', table)
        assert link is not None
        filtered = await client.get(link.group(1).replace("&amp;", "&"))
        assert re.findall(
            r'<a class="mono" href="[^"]*">([^<]*)</a>', filtered.text
        ) == ["Bread", "Apple"]

        product = await scratch_db["pc_products"].find_one({"name": "Anvil"})
        assert product is not None
        document = await client.get(f"/c/pc_products/d/{product['_id']}")
        assert "Berg" in document.text
        async with open_admin_client(
            scratch_db, AdminConfig(key=KEY), models=[Maker, Product]
        ) as plain:
            unlabeled = await plain.get(f"/c/pc_products/d/{product['_id']}")
        assert "Berg" not in unlabeled.text
        for hidden_field in ("secret_note", "maker", "place"):
            assert f'data-field="{hidden_field}"' not in document.text
        order = [
            document.text.index(f'data-field="{name}"')
            for name in ("kind", "name", "price", "note")
        ]
        assert order == sorted(order)
        for heading in ("Main", "Money", "Other"):
            assert f'class="doc-heading">{heading}<' in document.text
