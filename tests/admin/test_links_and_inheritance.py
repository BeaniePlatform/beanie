"""Feature tests for Link/BackLink fields, Document inheritance, and inline reference peek fragments."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from bson import ObjectId
from pydantic import ConfigDict, Field
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie.fields import BackLink, Link, PydanticObjectId
from beanie.platform.admin import AdminConfig
from beanie.platform.admin._security import csrf_token
from tests.support.admin import KEY, AdminClient
from tests.support.admin_flow import edit_inline, editable_fields
from tests.support.database import init_on

pytestmark = pytest.mark.feature

TOKEN = {"X-CSRF-Token": csrf_token(KEY)}
ANNA_ID = ObjectId("654f09a1d2c3b4a5f6e7d8c9")
ROME_ID = ObjectId("654f09a1d2c3b4a5f6e7d8ca")
ORDER_ID = ObjectId("6554a1f0c3b2d4e5f6a7b8c9")
NOBODY = "0" * 24


class Owner(Document):
    name: str

    class Settings:
        name = "owners"


class Pup(Document):
    name: str
    owner: Link[Owner]
    sitters: list[Link[Owner]] = Field(default_factory=list)

    class Settings:
        name = "pups"


class Master(Document):
    name: str
    pets: list[BackLink[Pet]] = Field(
        default_factory=list, json_schema_extra={"original_field": "master"}
    )

    class Settings:
        name = "masters"


class Pet(Document):
    name: str
    master: Link[Master]

    class Settings:
        name = "pet_records"


class Animal(Document):
    name: str

    class Settings:
        is_root = True


class Dog(Animal):
    barks: bool = True


class Cat(Animal):
    lives: int = 9


class CitiesRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "cities"


class CustomersRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "customers"


class OrdersRow(Document):
    model_config = ConfigDict(extra="allow")

    status: str
    customer: PydanticObjectId

    class Settings:
        name = "orders"


MODELS: tuple[type[Document], ...] = (
    CitiesRow,
    CustomersRow,
    OrdersRow,
)


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    await init_on(scratch_db, *MODELS, skip_indexes=True)
    return MODELS


# ---------------------------------------------------------------------- links


@pytest.fixture
async def link_world(
    scratch_db: AsyncDatabase[Any], make_client: Callable[..., Any]
) -> tuple[AdminClient, AsyncDatabase[Any], Owner, Owner, Pup]:
    await init_on(scratch_db, Owner, Pup)
    anna = await Owner(name="Anna").insert()
    bob = await Owner(name="Bob").insert()
    rex = await Pup(name="Rex", owner=anna, sitters=[bob]).insert()
    await Pup(name="Fido", owner=anna).insert()
    client = await make_client(AdminConfig(key=KEY), models=[Owner, Pup])
    return client, scratch_db, anna, bob, rex


async def test_the_stored_value_really_is_a_dbref(
    link_world: tuple[AdminClient, AsyncDatabase[Any], Owner, Owner, Pup],
) -> None:
    _, db, *_ = link_world
    stored = await db["pups"].find_one({"name": "Rex"})
    assert stored is not None
    assert type(stored["owner"]).__name__ == "DBRef"
    assert stored["owner"].collection == "owners"


async def test_the_document_shows_the_owner_with_a_name_and_a_link(
    link_world: tuple[AdminClient, AsyncDatabase[Any], Owner, Owner, Pup],
) -> None:
    client, _, anna, _, rex = link_world
    page = await client.get(f"/c/pups/d/{rex.id}")
    assert page.status_code == 200
    assert f'href="/c/owners/d/{anna.id}"' in page.text
    assert "Anna" in page.text


async def test_the_table_shows_the_owner_as_a_person(
    link_world: tuple[AdminClient, AsyncDatabase[Any], Owner, Owner, Pup],
) -> None:
    client, _, anna, *_ = link_world
    page = await client.get("/c/pups?view=table")
    assert f'href="/c/owners/d/{anna.id}"' in page.text
    assert "Anna" in page.text
    assert "DBRef(" not in page.text


async def test_the_owner_page_counts_what_points_at_it(
    link_world: tuple[AdminClient, AsyncDatabase[Any], Owner, Owner, Pup],
) -> None:
    client, _, anna, *_ = link_world
    page = await client.get(f"/c/owners/d/{anna.id}")
    assert page.status_code == 200
    assert "Referenced by" in page.text
    assert "pups" in page.text
    assert "2" in page.text.split("Referenced by")[1][:600]


async def test_a_link_can_be_filtered_by_the_id_of_the_owner(
    link_world: tuple[AdminClient, AsyncDatabase[Any], Owner, Owner, Pup],
) -> None:
    client, _, anna, *_ = link_world
    page = await client.get(f"/c/pups?f=owner%7Cis%7C{anna.id}")
    assert page.status_code == 200
    assert "Rex" in page.text
    assert "Fido" in page.text
    bob_page = await client.get("/c/pups?f=owner%7Cis%7C" + "0" * 24)
    assert "Rex" not in bob_page.text


async def test_the_list_and_the_json_views_show_the_reference(
    link_world: tuple[AdminClient, AsyncDatabase[Any], Owner, Owner, Pup],
) -> None:
    client, _, anna, *_ = link_world
    listed = await client.get("/c/pups")
    assert f'href="/c/owners/d/{anna.id}"' in listed.text
    assert "DBRef(" not in listed.text
    raw = await client.get("/c/pups?view=json")
    assert "DBRef(" not in raw.text
    assert str(anna.id) in raw.text


async def test_inside_a_list_of_links_every_item_leads_to_its_owner(
    link_world: tuple[AdminClient, AsyncDatabase[Any], Owner, Owner, Pup],
) -> None:
    client, _, _, bob, rex = link_world
    page = await client.get(f"/c/pups/d/{rex.id}/in?path=sitters")
    assert page.status_code == 200
    assert f'href="/c/owners/d/{bob.id}"' in page.text
    assert "DBRef(" not in page.text


async def test_inside_one_link_leads_to_its_owner(
    link_world: tuple[AdminClient, AsyncDatabase[Any], Owner, Owner, Pup],
) -> None:
    client, _, anna, _, rex = link_world
    page = await client.get(f"/c/pups/d/{rex.id}/in?path=owner")
    assert page.status_code == 200
    assert f'href="/c/owners/d/{anna.id}"' in page.text


async def test_a_model_with_a_back_link_shows_what_points_at_it(
    scratch_db: AsyncDatabase[Any], make_client: Callable[..., Any]
) -> None:
    await init_on(scratch_db, Master, Pet)
    sam = await Master(name="Sam").insert()
    await Pet(name="Kit", master=sam).insert()
    await Pet(name="Pip", master=sam).insert()
    client = await make_client(AdminConfig(key=KEY), models=[Master, Pet])
    page = await client.get(f"/c/masters/d/{sam.id}")
    assert page.status_code == 200
    assert "Referenced by" in page.text
    assert "pet_records" in page.text
    assert "2 documents" in page.text


# ---------------------------------------------------------------- inheritance


@pytest.fixture
async def animal_world(
    scratch_db: AsyncDatabase[Any], make_client: Callable[..., Any]
) -> tuple[AdminClient, AsyncDatabase[Any]]:
    await init_on(scratch_db, Animal, Dog, Cat)
    await Dog(name="Rex", barks=True).insert()
    await Cat(name="Tom", lives=7).insert()
    client = await make_client(AdminConfig(key=KEY), models=[Animal, Dog, Cat])
    return client, scratch_db


async def test_the_panel_starts_with_a_root_and_its_children(
    animal_world: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, _ = animal_world
    page = await client.get("/")
    assert page.status_code == 200
    assert 'href="/c/Animal"' in page.text
    assert 'href="/c/Dog"' not in page.text
    assert 'href="/c/Cat"' not in page.text


async def test_the_table_shows_the_class_of_each_document(
    animal_world: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, _ = animal_world
    page = await client.get("/c/Animal")
    assert page.status_code == 200
    assert "Rex" in page.text
    assert "Tom" in page.text
    assert "Animal.Dog" in page.text
    assert "Animal.Cat" in page.text


async def test_the_class_id_can_be_filtered(
    animal_world: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, _ = animal_world
    page = await client.get("/c/Animal?f=_class_id%7Cis%7CAnimal.Dog")
    assert "Rex" in page.text
    assert "Tom" not in page.text


async def test_a_document_shows_the_fields_of_its_class(
    animal_world: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, db = animal_world
    rex = await db["Animal"].find_one({"name": "Rex"})
    assert rex is not None
    page = await client.get(f"/c/Animal/d/{rex['_id']}")
    assert page.status_code == 200
    assert "barks" in page.text
    assert "lives" not in page.text


async def test_a_child_document_can_be_edited_and_keeps_its_class(
    animal_world: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, db = animal_world
    rex = await db["Animal"].find_one({"name": "Rex"})
    assert rex is not None
    page = await client.get(f"/c/Animal/d/{rex['_id']}")
    offered = editable_fields(page.text)
    assert "barks" in offered
    assert "lives" not in offered
    assert "_class_id" not in offered
    saved = await edit_inline(client, "Animal", rex["_id"], {"barks": "false"})
    assert saved["status"] == "saved", saved
    after = await db["Animal"].find_one({"_id": rex["_id"]})
    assert after is not None
    assert after["_class_id"] == rex["_class_id"]


@pytest.mark.parametrize("mode", ["list", "table"])
async def test_the_class_is_a_pill(
    animal_world: tuple[AdminClient, AsyncDatabase[Any]], mode: str
) -> None:
    client, _ = animal_world
    page = await client.get(f"/c/Animal?view={mode}")
    assert 'class="pill pill-info">Animal.Dog</span>' in page.text
    assert 'class="pill pill-info">Animal.Cat</span>' in page.text


async def test_there_is_a_button_for_each_class(
    animal_world: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, _ = animal_world
    page = await client.get("/c/Animal")
    assert "_class_id%7Cis%7CAnimal.Dog" in page.text
    assert "_class_id%7Cis%7CAnimal.Cat" in page.text
    only = await client.get("/c/Animal?f=_class_id%7Cis%7CAnimal.Cat")
    assert "Tom" in only.text
    assert "Rex" not in only.text


async def test_a_child_is_checked_with_its_own_class_on_edit(
    animal_world: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, db = animal_world
    tom = await db["Animal"].find_one({"name": "Tom"})
    assert tom is not None
    refused = await edit_inline(
        client, "Animal", tom["_id"], {"lives": "many"}
    )
    assert refused["status"] == "error"
    assert "lives" in refused["errors"][0]


# ----------------------------------------------------------------------- peek


@pytest.fixture
async def peek_world(
    scratch_db: AsyncDatabase[Any], make_client: Callable[..., Any]
) -> AdminClient:
    await scratch_db["cities"].insert_one({"_id": ROME_ID, "name": "Rome"})
    await scratch_db["customers"].insert_one(
        {
            "_id": ANNA_ID,
            "name": "Anna Berg",
            "city_id": ROME_ID,
            "password": "secret-anna",
        }
    )
    await scratch_db["orders"].insert_one(
        {"_id": ORDER_ID, "status": "paid", "customer": ANNA_ID}
    )
    return await make_client()


async def test_a_peek_is_a_fragment_with_a_title_and_a_way_to_the_page(
    peek_world: AdminClient,
) -> None:
    page = await peek_world.get(f"/c/orders/d/{ORDER_ID}/peek")
    assert page.status_code == 200
    assert "<html" not in page.text
    assert "paid" in page.text
    head = page.text.split("peek-body")[0]
    assert "orders" in head
    assert str(ORDER_ID)[:8] in head
    assert f'href="/c/orders/d/{ORDER_ID}"' in head
    assert ">Open<" in head


async def test_the_peek_title_names_the_document_when_it_has_a_name(
    peek_world: AdminClient,
) -> None:
    page = await peek_world.get(f"/c/customers/d/{ANNA_ID}/peek")
    assert "Anna Berg" in page.text.split("peek-body")[0]


async def test_a_link_inside_a_peek_opens_the_same_way(
    peek_world: AdminClient,
) -> None:
    first = await peek_world.get(f"/c/orders/d/{ORDER_ID}/peek")
    assert f'data-peek="/c/customers/d/{ANNA_ID}/peek"' in first.text
    second = await peek_world.get(f"/c/customers/d/{ANNA_ID}/peek")
    assert f'data-peek="/c/cities/d/{ROME_ID}/peek"' in second.text
    third = await peek_world.get(f"/c/cities/d/{ROME_ID}/peek")
    assert "Rome" in third.text
    assert "data-peek" not in third.text


async def test_a_missing_peek_target_says_so_in_the_place(
    peek_world: AdminClient,
) -> None:
    page = await peek_world.get(f"/c/customers/d/{NOBODY}/peek")
    assert page.status_code == 200
    assert "no longer exists" in page.text
    assert "<html" not in page.text


async def test_a_collection_that_cannot_be_read_says_so_in_peek(
    peek_world: AdminClient,
) -> None:
    page = await peek_world.get(f"/c/nothing/d/{NOBODY}/peek")
    assert page.status_code == 200
    assert "cannot be shown" in page.text
    bad = await peek_world.get("/c/customers/d/not-an-id/peek")
    assert bad.status_code == 200
    assert "cannot be shown" in bad.text


async def test_every_view_offers_the_expander_on_a_reference(
    peek_world: AdminClient,
) -> None:
    target = f'data-peek="/c/customers/d/{ANNA_ID}/peek"'
    for url in (
        "/c/orders",
        "/c/orders?view=json",
        f"/c/orders/d/{ORDER_ID}",
    ):
        page = await peek_world.get(url)
        assert target in page.text, url
        assert 'class="peek"' in page.text, url


async def test_the_table_opens_a_reference_in_a_row_under_it(
    peek_world: AdminClient,
) -> None:
    page = await peek_world.get("/c/orders?view=table")
    assert page.status_code == 200
    text = page.text
    target = f'data-peek="/c/customers/d/{ANNA_ID}/peek"'
    assert text.count(target) == 1
    button = text.split(target)[0].rsplit("<", 1)[1]
    assert button.startswith("button")
    row = text.split(target)[1].split("</tr>")[1]
    assert 'class="peek-row"' in row
    assert "hidden" in row
    assert 'class="peek"' in row
    assert "colspan=" in row


async def test_a_table_cell_that_is_not_a_reference_has_no_expander(
    peek_world: AdminClient,
) -> None:
    page = await peek_world.get("/c/cities?view=table")
    assert "data-peek" not in page.text


async def test_a_peek_opens_a_document_with_nested_values(
    scratch_db: AsyncDatabase[Any], make_client: Callable[..., Any]
) -> None:
    await scratch_db["orders"].insert_one(
        {
            "_id": ORDER_ID,
            "status": "paid",
            "items": [{"sku": "A-1", "qty": 2}],
            "address": {"city": "Rome"},
        }
    )
    page = await (await make_client()).get(f"/c/orders/d/{ORDER_ID}/peek")
    assert page.status_code == 200
    assert "A-1" in page.text
    assert "Rome" in page.text
