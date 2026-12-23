"""Feature tests for the rules a `ModelAdmin` is held to (nested paths, child classes, model rules)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from pydantic import BaseModel, model_validator
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie.exceptions import ModelAdminError
from beanie.platform.admin import ModelAdmin
from beanie.platform.admin._models import ModelCatalog
from tests.support.admin import EMBEDDED_TOKEN, SessionClient
from tests.support.admin_flow import edit_inline
from tests.support.database import init_on

pytestmark = pytest.mark.feature

TOKEN = EMBEDDED_TOKEN


class AddressPart(BaseModel):
    city: str
    street: str = ""


class LinePart(BaseModel):
    price: float


class Shop(Document):
    name: str
    address: AddressPart
    lines: list[LinePart] = []
    labels: dict[str, str] = {}

    class Settings:
        name = "shops"


class Animal(Document):
    name: str

    class Settings:
        is_root = True


class Dog(Animal):
    barks: bool = True


class Puppy(Dog):
    age_weeks: int = 8


class Cat(Animal):
    lives: int = 9


class Booking(Document):
    start: int
    end: int
    note: str = ""

    class Settings:
        name = "bookings"

    @model_validator(mode="after")
    def end_after_start(self) -> Booking:
        if self.end < self.start:
            raise ValueError("the end must not be before the start")
        return self


# ------------------------------------------------- BEANI-1292: nested paths


@pytest.fixture
async def shops(scratch_db: AsyncDatabase[Any]) -> None:
    await init_on(scratch_db, Shop)


NESTED_HINT = (
    "Name the whole top level field ('{top}'): a form locks a field, or "
    "leaves it out, as a whole."
)


@pytest.mark.usefixtures("shops")
@pytest.mark.parametrize(
    "path, top",
    [
        ("address.city", "address"),
        ("labels.color", "labels"),
        ("lines.price", "lines"),
    ],
    ids=[
        "field-of-a-sub-model",
        "key-of-a-free-form-dict",
        "field-of-a-list-of-sub-models",
    ],
)
def test_a_nested_path_in_a_form_rule_is_refused_at_the_start(
    path: str, top: str
) -> None:
    ShopAdmin = type("ShopAdmin", (ModelAdmin,), {"exclude": [path]})
    with pytest.raises(ModelAdminError) as caught:
        ModelCatalog.build([Shop], {Shop: ShopAdmin})
    assert str(caught.value) == (
        f"ShopAdmin.exclude: '{path}' is inside the field '{top}', "
        "not a field of its own"
    )
    assert caught.value.beanie_hint == NESTED_HINT.format(top=top)


@pytest.mark.usefixtures("shops")
def test_a_nested_field_reference_is_refused_like_its_string() -> None:
    class ShopAdmin(ModelAdmin):
        exclude = [Shop.address.city]

    with pytest.raises(ModelAdminError) as caught:
        ModelCatalog.build([Shop], {Shop: ShopAdmin})
    assert str(caught.value) == (
        "ShopAdmin.exclude: 'address.city' is inside the field "
        "'address', not a field of its own"
    )
    assert caught.value.beanie_hint == NESTED_HINT.format(top="address")


@pytest.mark.usefixtures("shops")
def test_a_whole_field_stays_a_form_rule_and_a_nested_path_stays_a_list_rule() -> (
    None
):
    class ShopAdmin(ModelAdmin):
        exclude = ["labels"]
        list_display = [Shop.name, Shop.address.city]
        fields = ["name", "address.city"]

    view = ModelCatalog.build([Shop], {Shop: ShopAdmin}).view("shops")
    assert view is not None
    assert view.exclude == ("labels",)
    assert view.list_display == ("name", "address.city")
    assert view.fields == ("name", "address.city")


@pytest.fixture
async def animals(scratch_db: AsyncDatabase[Any]) -> None:
    await init_on(scratch_db, Animal, Dog, Puppy, Cat)


def child_hint(page: str, child: str) -> str:
    return (
        "A root and its children are one page. Put the options in the "
        f"ModelAdmin of {page} and take {child} out of the registry."
    )


class AnimalAdmin(ModelAdmin):
    list_per_page = 7


class DogAdmin(ModelAdmin):
    exclude = ["barks"]


class PuppyAdmin(ModelAdmin):
    exclude = ["age_weeks"]


@pytest.mark.usefixtures("animals")
@pytest.mark.parametrize(
    "models, registry, owner, child, page",
    [
        (
            [Animal, Dog],
            {Animal: AnimalAdmin, Dog: DogAdmin},
            "DogAdmin",
            Dog,
            Animal,
        ),
        ([Animal, Dog], {Dog: DogAdmin}, "DogAdmin", Dog, Animal),
        ([Animal, Dog], {Dog: ModelAdmin}, "ModelAdmin", Dog, Animal),
        ([Animal, Dog], {Dog: DogAdmin()}, "DogAdmin", Dog, Animal),
        (
            [Animal, Dog, Puppy],
            {Puppy: PuppyAdmin},
            "PuppyAdmin",
            Puppy,
            Animal,
        ),
        ([Dog, Puppy], {Puppy: PuppyAdmin}, "PuppyAdmin", Puppy, Dog),
        ([Puppy, Dog], {Puppy: PuppyAdmin}, "PuppyAdmin", Puppy, Dog),
    ],
    ids=[
        "with-root",
        "child-only",
        "plain-class",
        "instance",
        "grandchild",
        "root-absent",
        "root-absent-child-first",
    ],
)
def test_a_model_admin_for_a_child_class_is_refused_not_dropped(
    models: list[Any],
    registry: dict[Any, Any],
    owner: str,
    child: type[Document],
    page: type[Document],
) -> None:
    with pytest.raises(ModelAdminError) as caught:
        ModelCatalog.build(models, registry)
    assert str(caught.value) == (
        f"{owner} is set for {child.__name__}, a child of {page.__name__}, "
        "and the panel has one page for the whole family"
    )
    assert caught.value.beanie_hint == child_hint(
        page.__name__, child.__name__
    )


SIBLINGS_HINT = "Add the root Animal of the family to the panel."


@pytest.mark.usefixtures("animals")
@pytest.mark.parametrize(
    "models, registry, names",
    [
        ([Dog, Cat], {}, "Cat, Dog"),
        ([Cat, Dog], {}, "Cat, Dog"),
        ([Dog, Cat], {Cat: ModelAdmin}, "Cat, Dog"),
    ],
    ids=["siblings", "siblings-reversed", "siblings-with-admin"],
)
def test_classes_of_one_collection_with_no_class_above_all_are_refused(
    models: list[Any], registry: dict[Any, Any], names: str
) -> None:
    with pytest.raises(ModelAdminError) as caught:
        ModelCatalog.build(models, registry)
    assert str(caught.value) == (
        f"{names} share the collection 'Animal' and no one class is above "
        "all of them"
    )
    assert caught.value.beanie_hint == SIBLINGS_HINT


@pytest.mark.usefixtures("animals")
def test_siblings_with_their_root_in_the_panel_are_one_page() -> None:
    catalog = ModelCatalog.build([Dog, Cat, Animal], {Animal: AnimalAdmin})
    view = catalog.view("Animal")
    assert view is not None
    assert view.model is Animal
    assert view.page_size == 7
    assert sorted(view.classes) == ["Animal", "Animal.Cat", "Animal.Dog"]


@pytest.mark.usefixtures("animals")
def test_the_topmost_class_in_the_panel_is_the_page_whatever_the_order() -> (
    None
):
    view = ModelCatalog.build([Puppy, Dog], {Dog: DogAdmin}).view("Animal")
    assert view is not None
    assert view.model is Dog
    assert view.exclude == ("barks",)


@pytest.mark.usefixtures("animals")
def test_a_child_is_the_root_of_its_page_when_the_root_is_not_in_the_panel() -> (
    None
):
    view = ModelCatalog.build([Dog], {Dog: DogAdmin}).view("Animal")
    assert view is not None
    assert view.model is Dog
    assert view.exclude == ("barks",)


@pytest.mark.usefixtures("animals")
def test_the_admin_of_the_root_holds_for_the_whole_family() -> None:
    class AnimalAdmin(ModelAdmin):
        list_per_page = 7
        exclude = ["name"]

    view = ModelCatalog.build([Animal, Dog], {Animal: AnimalAdmin}).view(
        "Animal"
    )
    assert view is not None
    assert view.page_size == 7
    assert view.exclude == ("name",)
    assert sorted(view.classes) == ["Animal", "Animal.Dog"]


# ------------------------------------- BEANI-989: a rule of the whole model


@pytest.fixture
async def bookings(
    scratch_db: AsyncDatabase[Any], make_embedded_client: Callable[..., Any]
) -> tuple[SessionClient, AsyncDatabase[Any], str]:
    await init_on(scratch_db, Booking)
    await scratch_db["bookings"].insert_one({"start": 2, "end": 5})
    client = await make_embedded_client(
        None, models=[Booking], registry={Booking: ModelAdmin}
    )
    stored = await scratch_db["bookings"].find_one({})
    assert stored is not None
    return client, scratch_db, str(stored["_id"])


async def _end(db: AsyncDatabase[Any]) -> int:
    stored = await db["bookings"].find_one({})
    assert stored is not None
    return int(stored["end"])


RULE_LINE = "the document: Value error, the end must not be before the start"


async def test_an_edit_that_breaks_a_rule_of_the_model_is_refused(
    bookings: tuple[SessionClient, AsyncDatabase[Any], str],
) -> None:
    client, db, doc_id = bookings
    refused = await edit_inline(client, "bookings", doc_id, {"end": "1"})
    assert refused["status"] == "error"
    assert RULE_LINE in refused["errors"]
    assert await _end(db) == 5
    allowed = await edit_inline(client, "bookings", doc_id, {"end": "9"})
    assert allowed["status"] == "saved", allowed


async def test_an_inline_edit_that_breaks_a_rule_of_the_model_is_not_saved(
    bookings: tuple[SessionClient, AsyncDatabase[Any], str],
) -> None:
    client, db, doc_id = bookings

    async def send(new: str) -> dict[str, Any]:
        reply = await client.post(
            "/c/bookings/inline",
            json={
                "documents": [
                    {
                        "id": doc_id,
                        "fields": [
                            {
                                "name": "end",
                                "old": "5",
                                "new": new,
                                "force": False,
                            }
                        ],
                    }
                ]
            },
            headers=TOKEN,
        )
        assert reply.status_code == 200, reply.text
        [result] = reply.json()["results"]
        return dict(result)

    refused = await send("1")
    assert refused["status"] == "error"
    assert refused["errors"] == [RULE_LINE]
    assert await _end(db) == 5
    assert (await send("9"))["status"] == "saved"
    assert await _end(db) == 9


async def test_a_stored_document_that_breaks_a_rule_cannot_be_saved_by_an_unrelated_edit(
    bookings: tuple[SessionClient, AsyncDatabase[Any], str],
) -> None:
    client, db, doc_id = bookings
    await db["bookings"].update_one({}, {"$set": {"start": 5, "end": 2}})
    refused = await edit_inline(client, "bookings", doc_id, {"note": "hello"})
    assert refused["status"] == "error"
    assert RULE_LINE in " ".join(refused["errors"])
    stored = await db["bookings"].find_one({})
    assert stored is not None
    assert stored.get("note", "") == ""
    # a stored row the model cannot read is repaired by a write by query
    repair = await edit_inline(client, "bookings", doc_id, {"end": "9"})
    assert repair["status"] == "error", repair
    assert "write by query" in " ".join(repair["errors"])


class Strict(Document):
    name: str
    model_config = {"extra": "forbid"}

    class Settings:
        name = "stricts"


@pytest.fixture
async def stricts(
    scratch_db: AsyncDatabase[Any], make_embedded_client: Callable[..., Any]
) -> tuple[SessionClient, AsyncDatabase[Any], str]:
    await init_on(scratch_db, Strict)
    await scratch_db["stricts"].insert_one({"name": "Old", "stray": True})
    client = await make_embedded_client(
        None, models=[Strict], registry={Strict: ModelAdmin}
    )
    stored = await scratch_db["stricts"].find_one({})
    assert stored is not None
    return client, scratch_db, str(stored["_id"])


async def test_a_stray_stored_name_refuses_an_edit_of_another_field(
    stricts: tuple[SessionClient, AsyncDatabase[Any], str],
) -> None:
    client, _, doc_id = stricts
    refused = await edit_inline(client, "stricts", doc_id, {"name": "New"})
    assert refused["status"] == "error"
    assert "stray" in " ".join(refused["errors"])


class Slot(Document):
    start: int
    end: int
    note: str = ""
    tag: str

    class Settings:
        name = "slots"

    @model_validator(mode="after")
    def end_after_start(self) -> Slot:
        if self.end < self.start:
            raise ValueError("the end must not be before the start")
        return self


async def test_characterization_a_broken_field_nobody_touched_refuses_before_the_model_rule_is_judged(
    scratch_db: AsyncDatabase[Any], make_embedded_client: Callable[..., Any]
) -> None:
    """Pydantic skips an after-rule while a field fails: the broken field
    refuses the edit by itself, and the rule is judged once it is repaired."""
    await init_on(scratch_db, Slot)
    await scratch_db["slots"].insert_one({"start": 2, "end": 5, "tag": 7})
    client = await make_embedded_client(
        None, models=[Slot], registry={Slot: ModelAdmin}
    )
    stored = await scratch_db["slots"].find_one({})
    assert stored is not None
    doc_id = str(stored["_id"])
    refused = await edit_inline(client, "slots", doc_id, {"end": "1"})
    assert refused["status"] == "error"
    text = " ".join(refused["errors"])
    assert "tag" in text
    assert RULE_LINE not in text
