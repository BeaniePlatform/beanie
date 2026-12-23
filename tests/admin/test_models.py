"""Unit tests for ModelAdmin options, ModelCatalog, stored field paths, and sidebar sections."""

from __future__ import annotations

from collections.abc import Callable
from types import SimpleNamespace
from typing import Annotated, Any, ClassVar

import pytest
from bson import ObjectId
from pydantic import BaseModel, Field
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document, View
from beanie.exceptions import ModelAdminError
from beanie.fields import FileRule, StoredFile
from beanie.platform.admin import AdminConfig, ModelAdmin
from beanie.platform.admin._app import AdminState
from beanie.platform.admin._models import ModelCatalog, field_at
from tests.support.admin import KEY
from tests.support.database import init_on

pytestmark = pytest.mark.unit


class AddressPart(BaseModel):
    city: str
    zip_code: str = Field(alias="zip")


class Product(Document):
    name: str
    price: float
    tags: list[str] = Field(default_factory=list)
    address: AddressPart | None = None
    extra: dict[str, int] = Field(default_factory=dict)

    class Settings:
        name = "products"


class Order(Document):
    total: float

    class Settings:
        name = "orders"


@pytest.fixture
async def shop(scratch_db: AsyncDatabase[Any]) -> SimpleNamespace:
    await init_on(scratch_db, Product, Order)

    class ProductAdmin(ModelAdmin):
        model_label = "Products"
        group = "Shop"
        list_display = [Product.name, Product.price, Product.address.city]
        ordering = [-Product.price, "name"]
        search_fields = [Product.name]
        list_filter = ["tags"]
        list_per_page = 50
        exclude = ["extra"]

    def catalog(**registry: Any) -> ModelCatalog:
        return ModelCatalog.build(
            [Product, Order], {Product: ProductAdmin, **registry}
        )

    return SimpleNamespace(admin=ProductAdmin, catalog=catalog)


# ------------------------------------------------------------ field references


def test_a_reference_and_its_string_are_the_same_field(
    shop: SimpleNamespace,
) -> None:
    assert field_at(Product, Product.name).path == "name"
    assert field_at(Product, "name").path == "name"


def test_the_id_is_stored_as_underscore_id() -> None:
    assert field_at(Product, "id").path == "_id"
    assert field_at(Product, "_id").path == "_id"


def test_a_nested_field_is_followed_and_aliases_are_understood(
    shop: SimpleNamespace,
) -> None:
    assert field_at(Product, Product.address.city).path == "address.city"
    assert field_at(Product, "address.zip_code").path == "address.zip"
    assert field_at(Product, "address.zip").path == "address.zip"


def test_a_free_form_dict_accepts_any_key_below_it() -> None:
    assert (
        field_at(Product, "extra.anything.at.all").path
        == "extra.anything.at.all"
    )


def test_a_wrong_name_is_an_error_with_a_suggestion() -> None:
    with pytest.raises(
        ModelAdminError,
        match=r"'nme' is not a field of Product; did you mean 'name'\?\Z",
    ) as caught:
        field_at(Product, "nme")
    assert caught.value.beanie_hint is not None
    assert "fields of the model" in caught.value.beanie_hint


def test_a_sub_field_of_a_plain_field_is_an_error() -> None:
    with pytest.raises(ModelAdminError, match="no sub field") as caught:
        field_at(Product, "price.cents")
    assert caught.value.beanie_hint is not None
    assert "sub model" in caught.value.beanie_hint


# ------------------------------------------------------------------ the options


def test_options_are_turned_into_stored_names(shop: SimpleNamespace) -> None:
    view = shop.catalog().view("products")
    assert view.list_display == ("name", "price", "address.city")
    assert view.ordering == ("-price", "name")
    assert view.page_size == 50
    assert view.model_label == "Products"
    assert view.group == "Shop"


def test_a_model_without_an_admin_gets_the_defaults(
    shop: SimpleNamespace,
) -> None:
    view = shop.catalog().view("orders")
    assert view.model_label == "orders"
    assert view.page_size == 20
    assert view.list_display == ()
    assert view.hidden is False


def test_the_schema_comes_from_the_model_not_from_a_sample(
    shop: SimpleNamespace,
) -> None:
    schema = shop.catalog().view("products").schema
    assert schema.source == "model"
    assert {f.name for f in schema.root.fields} >= {"name", "price", "tags"}


def test_a_bad_option_names_the_class_and_the_option() -> None:
    class BrokenAdmin(ModelAdmin):
        list_display = ["name", "pricee"]

    with pytest.raises(
        ModelAdminError, match=r"BrokenAdmin\.list_display.*pricee"
    ) as caught:
        ModelCatalog.build([Product], {Product: BrokenAdmin})
    assert caught.value.beanie_hint is not None
    assert "fields of the model" in caught.value.beanie_hint


def test_a_page_size_below_one_is_refused() -> None:
    class BrokenAdmin(ModelAdmin):
        list_per_page = 0

    with pytest.raises(ModelAdminError, match="list_per_page") as caught:
        ModelCatalog.build([Product], {Product: BrokenAdmin})
    assert caught.value.beanie_hint is not None
    assert "list_per_page = 50" in caught.value.beanie_hint


def test_an_option_the_model_admin_does_not_have_is_refused_at_start() -> None:
    class TypoAdmin(ModelAdmin):
        list_dispaly = ["name"]

    class RemovedAdmin(ModelAdmin):
        readonly_fields = ["name"]

    for admin, option in (
        (TypoAdmin, "list_dispaly"),
        (RemovedAdmin, "readonly_fields"),
    ):
        with pytest.raises(ModelAdminError, match=option) as caught:
            ModelCatalog.build([Product], {Product: admin})
        assert admin.__name__ in str(caught.value)
        assert caught.value.beanie_hint is not None
        for known in ("list_display", "exclude", "run_hooks"):
            assert known in caught.value.beanie_hint


def test_a_name_that_only_ends_in_double_underscores_is_an_option_typo() -> (
    None
):
    class TypoAdmin(ModelAdmin):
        list_display__ = ["name"]

    with pytest.raises(ModelAdminError, match="list_display__"):
        ModelCatalog.build([Product], {Product: TypoAdmin})


def test_an_unknown_option_of_an_inherited_class_is_refused_too() -> None:
    class ParentAdmin(ModelAdmin):
        list_dispaly = ["name"]

    class ChildAdmin(ParentAdmin):
        group = "Shop"

    with pytest.raises(ModelAdminError, match="list_dispaly"):
        ModelCatalog.build([Product], {Product: ChildAdmin()})


def test_a_model_only_in_the_registry_is_still_shown(
    shop: SimpleNamespace,
) -> None:
    found = ModelCatalog.build([], {Product: shop.admin()})
    assert found.view("products") is not None


def test_an_admin_class_or_an_instance_both_work(
    shop: SimpleNamespace,
) -> None:
    for entry in (shop.admin, shop.admin()):
        assert ModelCatalog.build([Product], {Product: entry}).view("products")


# -------------------------------------------------------------- forms and rules


def test_fields_and_exclude_decide_what_the_form_shows(
    shop: SimpleNamespace,
) -> None:
    view = shop.catalog().view("products")
    assert view.editable("name")
    assert view.editable("price")
    assert view.editable("extra")
    assert not view.editable("invented")
    assert not view.editable("_id")
    assert view.shown("price")
    assert not view.shown("extra")


def test_with_fields_only_those_are_shown() -> None:
    class NarrowAdmin(ModelAdmin):
        fields = ["name"]

    view = ModelCatalog.build([Product], {Product: NarrowAdmin}).view(
        "products"
    )
    assert view is not None
    assert view.editable("name")
    assert view.editable("tags")
    assert not view.shown("price")
    assert not view.shown("tags")


def test_fieldsets_name_the_fields_that_are_shown(
    shop: SimpleNamespace,
) -> None:
    class SectionedAdmin(ModelAdmin):
        fieldsets = [
            ("Main", {"fields": [Product.name]}),
            (None, {"fields": ["price"]}),
        ]

    view = ModelCatalog.build([Product], {Product: SectionedAdmin}).view(
        "products"
    )
    assert view is not None
    assert view.fieldsets == (("Main", ("name",)), (None, ("price",)))
    assert view.fields == ("name", "price")


# ------------------------------------------------------------------- side list


def test_the_side_list_groups_hides_and_puts_other_collections_last(
    shop: SimpleNamespace,
) -> None:
    class HiddenAdmin(ModelAdmin):
        hidden = True

    found = ModelCatalog.build(
        [Product, Order], {Product: shop.admin, Order: HiddenAdmin}
    )
    sections = found.sections(["orders", "products", "logs", "zzz"])
    assert [s["group"] for s in sections] == ["Shop", "Other collections"]
    assert sections[0]["entries"] == [
        {"name": "products", "label": "Products"}
    ]
    assert [i["name"] for i in sections[1]["entries"]] == ["logs", "zzz"]


def test_without_models_the_side_list_is_one_plain_list() -> None:
    sections = ModelCatalog().sections(["b", "a"])
    assert sections == [
        {
            "group": None,
            "entries": [
                {"name": "a", "label": "a"},
                {"name": "b", "label": "b"},
            ],
        }
    ]
    assert not ModelCatalog()


# ------------------------------------------------------- models not initialised


def test_an_uninitialised_model_cannot_vouch_for_a_change() -> None:
    class UnboundEntry(Document):
        name: str

    view = ModelCatalog.build([UnboundEntry]).view("UnboundEntry")
    assert view is not None
    problems = view.problems({"name": "x"})
    assert len(problems) == 1
    assert "init_beanie" in problems[0]


async def test_the_panel_validates_initialised_models_when_connected(
    scratch_db: AsyncDatabase[Any], make_client: Callable[..., Any]
) -> None:
    class LateEntry(Document):
        name: str

        class Settings:
            name = "later"

    await init_on(
        scratch_db, LateEntry, skip_indexes=True, skip_search_indexes=True
    )
    client = await make_client(models=[LateEntry])
    await client.get("/")
    view = client.app.state.admin.models.view("later")
    assert view.problems({"name": "x"}) == []
    assert view.problems({"name": 5}) != []


async def test_the_file_data_of_a_stored_document_is_not_blamed(
    scratch_db: AsyncDatabase[Any],
) -> None:
    class ApplicantProfile(Document):
        name: str
        avatar: Annotated[StoredFile, FileRule(max_size=100)] = StoredFile()

        class Settings:
            name = "applicant_profiles"

    await init_on(scratch_db, ApplicantProfile)
    view = ModelCatalog.build([ApplicantProfile]).view("applicant_profiles")
    assert view is not None
    row = {
        "name": "x",
        "avatar": {
            "id": ObjectId(),
            "filename": "a.png",
            "content_type": "image/png",
            "size": 3,
        },
    }
    assert view.problems(row) == []


# ------------------------------------------------------------ document labels


def test_a_document_label_is_turned_into_a_stored_name(
    shop: SimpleNamespace,
) -> None:
    class NamedAdmin(shop.admin):
        document_label = Product.address.city

    view = ModelCatalog.build([Product, Order], {Product: NamedAdmin}).view(
        "products"
    )
    assert view is not None
    assert view.document_label == "address.city"


def test_no_document_label_is_none_by_default(shop: SimpleNamespace) -> None:
    assert shop.catalog().view("products").document_label is None


def test_a_wrong_document_label_is_an_error_naming_the_option(
    shop: SimpleNamespace,
) -> None:
    class BrokenLabelAdmin(shop.admin):
        document_label = "nmae"

    with pytest.raises(
        ModelAdminError, match=r"BrokenLabelAdmin\.document_label.*nmae"
    ) as caught:
        ModelCatalog.build([Product, Order], {Product: BrokenLabelAdmin})
    assert caught.value.beanie_hint is not None
    assert "fields of the model" in caught.value.beanie_hint


class UnboundGauge(View):
    name: str

    class Settings:
        name = "unbound_gauges"
        source = Product
        pipeline: ClassVar[list[dict[str, Any]]] = []


def test_an_uninitialised_view_cannot_vouch_for_a_change() -> None:
    view = ModelCatalog.build([UnboundGauge]).view("unbound_gauges")
    assert view is not None
    problems = view.problems({"name": "x"})
    assert len(problems) == 1
    assert "init_beanie" in problems[0]


async def test_the_panel_connection_says_an_uninitialised_view_is_not_set_up(
    scratch_db: AsyncDatabase[Any],
) -> None:
    state = AdminState(AdminConfig(key=KEY), None, None, scratch_db)
    state.models = ModelCatalog.build([UnboundGauge])
    assert await state._connect() is False
    assert state.error is not None
    assert "UnboundGauge is not initialized" in state.error
    assert "init_beanie" in state.error
