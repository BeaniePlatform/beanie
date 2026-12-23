"""Unit tests for Beanie View support in introspection (`from_models`, `class_models`)
and Admin model catalog registration."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import BaseModel, Field

from beanie import Document, View
from beanie.exceptions import IntrospectionError
from beanie.fields import Link, Sensitive
from beanie.platform.admin import AdminConfig, ModelAdmin, create_admin_app
from beanie.platform.admin._models import ModelCatalog
from beanie.platform.introspection._ir import BsonType, ObjectType, Scalar
from beanie.platform.introspection._models import class_models, from_models

pytestmark = pytest.mark.unit


class Gadget(Document):
    name: str
    price: int

    class Settings:
        name = "tm_gadgets"


class GadgetView(View):
    name: str
    price: int

    class Settings:
        name = "tm_gadget_view"
        source = Gadget
        pipeline = [{"$match": {"price": {"$gte": 10}}}]


class DefaultGadgetView(View):
    name: str

    class Settings:
        source = Gadget
        pipeline = [{"$project": {"name": 1}}]


class StringSourceView(View):
    name: str

    class Settings:
        name = "string_source_view"
        source = "raw_gadgets"
        pipeline = [{"$project": {"name": 1}}]


class BareView(View):
    label: str


class ImplicitSourceItem(Document):
    label: str


class ImplicitDocSourceView(View):
    label: str

    class Settings:
        name = "implicit_doc_source_view"
        source = ImplicitSourceItem
        pipeline = [{"$project": {"label": 1}}]


class RootVehicle(Document):
    brand: str

    class Settings:
        name = "vehicles"
        is_root = True


class ChildTruck(RootVehicle):
    axles: int


class TruckView(View):
    brand: str
    axles: int

    class Settings:
        name = "truck_view"
        source = ChildTruck
        pipeline = [{"$project": {"brand": 1, "axles": 1}}]


class NestedGadgetView(View):
    name: str

    class Settings:
        name = "nested_gadget_view"
        source = GadgetView
        pipeline = [{"$project": {"name": 1}}]


class GadgetDetailPart(BaseModel):
    weight: float
    hidden_note: str = Field(default="", exclude=True)


class RichGadgetView(View):
    name: str
    note: str | None = None
    detail: GadgetDetailPart
    scratch: str = Field(default="", exclude=True)
    owner: Link[Gadget]
    secret_code: Sensitive[str]

    class Settings:
        name = "rich_gadget_view"
        source = Gadget
        pipeline = [{"$match": {"price": {"$gte": 1}}}]


class AliasedIdView(View):
    category: str = Field(alias="_id")
    total: int

    class Settings:
        name = "aliased_id_view"
        source = Gadget
        pipeline = [{"$group": {"_id": "$name", "total": {"$sum": "$price"}}}]


class PlainIdView(View):
    id: int
    label: str

    class Settings:
        name = "plain_id_view"
        source = Gadget
        pipeline = [{"$project": {"id": 1, "label": "$name"}}]


class PlainPart(BaseModel):
    label: str


class GadgetViewAdmin(ModelAdmin):
    model_label = "Expensive Gadgets"
    list_display = ("name", "price")


def test_from_models_reads_view_alongside_document() -> None:
    schema = from_models([Gadget, GadgetView])

    doc_col = schema.collection("tm_gadgets")
    assert doc_col is not None
    assert doc_col.kind == "collection"

    view_col = schema.collection("tm_gadget_view")
    assert view_col is not None
    assert view_col.kind == "view"
    assert view_col.source == "model"
    assert view_col.view_of == "tm_gadgets"
    assert view_col.indexes == ()
    assert view_col.validator is None
    assert view_col.id_type == ()

    fields = {field.name: field for field in view_col.root.fields}
    assert set(fields) == {"name", "price"}
    assert fields["name"].types == (Scalar(BsonType.STRING),)
    assert fields["name"].required is True
    assert fields["price"].types == (Scalar(BsonType.INT),)
    assert fields["price"].required is True


def test_from_models_view_default_name_and_source_variants() -> None:
    schema = from_models(
        [
            DefaultGadgetView,
            StringSourceView,
            BareView,
            ImplicitDocSourceView,
            TruckView,
            NestedGadgetView,
        ]
    )

    default_col = schema.collection("DefaultGadgetView")
    assert default_col is not None
    assert default_col.kind == "view"
    assert default_col.view_of == "tm_gadgets"

    str_source_col = schema.collection("string_source_view")
    assert str_source_col is not None
    assert str_source_col.kind == "view"
    assert str_source_col.view_of == "raw_gadgets"

    bare_col = schema.collection("BareView")
    assert bare_col is not None
    assert bare_col.kind == "view"
    assert bare_col.view_of is None

    implicit_doc_col = schema.collection("implicit_doc_source_view")
    assert implicit_doc_col is not None
    assert implicit_doc_col.kind == "view"
    assert implicit_doc_col.view_of == "ImplicitSourceItem"

    child_doc_col = schema.collection("truck_view")
    assert child_doc_col is not None
    assert child_doc_col.kind == "view"
    assert child_doc_col.view_of == "vehicles"

    view_on_view_col = schema.collection("nested_gadget_view")
    assert view_on_view_col is not None
    assert view_on_view_col.kind == "view"
    assert view_on_view_col.view_of == "tm_gadget_view"


def test_from_models_view_converts_rich_field_types() -> None:
    schema = from_models([RichGadgetView])

    view_col = schema.collection("rich_gadget_view")
    assert view_col is not None
    assert view_col.kind == "view"

    fields = {field.name: field for field in view_col.root.fields}
    assert set(fields) == {"name", "note", "detail", "owner", "secret_code"}
    assert "scratch" not in fields

    assert fields["note"].types == (Scalar(BsonType.STRING),)
    assert fields["note"].nullable is True
    assert fields["note"].required is False

    detail_type = fields["detail"].types[0]
    assert isinstance(detail_type, ObjectType)
    assert {f.name for f in detail_type.fields} == {"weight"}
    weight_field = detail_type.field("weight")
    assert weight_field is not None
    assert weight_field.types == (Scalar(BsonType.DOUBLE),)

    assert fields["owner"].types == (Scalar(BsonType.DB_POINTER),)
    assert fields["owner"].hints.ref_collection == "tm_gadgets"

    assert fields["secret_code"].types == (Scalar(BsonType.STRING),)
    assert fields["secret_code"].hints.sensitive is True


def test_from_models_view_extracts_aliased_id_and_keeps_plain_id_field() -> (
    None
):
    schema = from_models([AliasedIdView, PlainIdView])

    aliased = schema.collection("aliased_id_view")
    assert aliased is not None
    assert aliased.id_type == (Scalar(BsonType.STRING),)
    assert {f.name for f in aliased.root.fields} == {"total"}

    plain = schema.collection("plain_id_view")
    assert plain is not None
    assert plain.id_type == ()
    assert {f.name for f in plain.root.fields} == {"id", "label"}


def test_from_models_view_rejects_duplicate_collection_names() -> None:
    class ClashingGadgetView(View):
        name: str

        class Settings:
            name = "tm_gadgets"
            source = Gadget
            pipeline = [{"$project": {"name": 1}}]

    class ClashingMirrorView(View):
        name: str

        class Settings:
            name = "tm_gadget_view"
            source = Gadget
            pipeline = [{"$project": {"name": 1}}]

    cases: list[tuple[list[type], str]] = [
        ([Gadget, ClashingGadgetView], "tm_gadgets"),
        ([ClashingGadgetView, Gadget], "tm_gadgets"),
        ([GadgetView, ClashingMirrorView], "tm_gadget_view"),
        ([GadgetView, GadgetView], "tm_gadget_view"),
    ]
    for models, expected_collection in cases:
        with pytest.raises(IntrospectionError) as caught:
            from_models(models)
        message = str(caught.value)
        assert "more than one model" in message
        assert expected_collection in message
        hint = caught.value.beanie_hint
        assert "Settings" in hint
        assert "collection name" in hint


def test_from_models_rejects_non_document_and_non_view_with_clear_message() -> (
    None
):
    with pytest.raises(IntrospectionError) as part_error:
        from_models([PlainPart])
    part_message = str(part_error.value)
    assert "Document" in part_message
    assert "View" in part_message
    assert "Document" in part_error.value.beanie_hint
    assert "View" in part_error.value.beanie_hint

    bad: list[Any] = ["not_a_model"]
    with pytest.raises(IntrospectionError) as non_class_error:
        from_models(bad)
    non_class_message = str(non_class_error.value)
    assert "Document" in non_class_message
    assert "View" in non_class_message
    assert "Document" in non_class_error.value.beanie_hint
    assert "View" in non_class_error.value.beanie_hint


def test_class_models_ignores_views_and_keeps_document_families() -> None:
    assert class_models([GadgetView]) == {}
    assert class_models([Gadget, GadgetView]) == {}
    assert class_models([RootVehicle, ChildTruck, GadgetView]) == {
        "RootVehicle": RootVehicle,
        "RootVehicle.ChildTruck": ChildTruck,
    }


def test_model_catalog_build_accepts_view_alongside_document() -> None:
    catalog = ModelCatalog.build(
        [Gadget, GadgetView, DefaultGadgetView],
        registry={GadgetView: GadgetViewAdmin},
    )

    doc_view = catalog.view("tm_gadgets")
    assert doc_view is not None
    assert doc_view.schema.kind == "collection"

    view_entry = catalog.view("tm_gadget_view")
    assert view_entry is not None
    assert view_entry.schema.kind == "view"
    assert view_entry.collection == "tm_gadget_view"
    assert view_entry.model_label == "Expensive Gadgets"
    assert view_entry.list_display == ("name", "price")

    default_entry = catalog.view("DefaultGadgetView")
    assert default_entry is not None
    assert default_entry.schema.kind == "view"
    assert default_entry.collection == "DefaultGadgetView"


def test_create_admin_app_accepts_view_model() -> None:
    app = create_admin_app(
        AdminConfig(key="view-registration-key"),
        models=[Gadget, GadgetView],
    )
    catalog = app.state.admin.models
    doc_entry = catalog.view("tm_gadgets")
    assert doc_entry is not None
    assert doc_entry.model is Gadget
    assert doc_entry.schema.kind == "collection"

    view_entry = catalog.view("tm_gadget_view")
    assert view_entry is not None
    assert view_entry.model is GadgetView
    assert view_entry.schema.kind == "view"
