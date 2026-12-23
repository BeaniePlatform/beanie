"""Runtime Document building, schema-derived models, generic models, and
Python annotation conversion for introspection."""

import copy
import datetime
import decimal
import enum
import operator
import re
import types
import uuid
from typing import (
    Annotated,
    Any,
    ForwardRef,
    Generic,
    Literal,
    Optional,
    TypeVar,
    Union,
    get_args,
    get_origin,
)

import pytest
from bson import Binary, DBRef, Decimal128, ObjectId, Regex, Timestamp
from pydantic import BaseModel, ValidationError

from beanie import Document
from beanie._odm.registry import DocsRegistry
from beanie._rights_patterns import Name, Prefix
from beanie.exceptions import LinkTargetNotListedError
from beanie.fields import BackLink, Link
from beanie.platform.introspection import _builder as builder
from beanie.platform.introspection._description import describe_models
from beanie.platform.introspection._drift import compare_descriptions
from beanie.platform.introspection._inspector import (
    inspect_collection,
    inspect_database,
)
from beanie.platform.introspection._ir import (
    AnyType,
    ArrayType,
    DynamicKeys,
    FieldSchema,
    Hints,
    IndexSpec,
    ObjectType,
    Scalar,
)
from beanie.platform.introspection._models import (
    _AnnotationConverter,
    from_models,
)
from beanie.platform.introspection._sampler import SampleOptions
from tests.support.database import init_on, scratch_database
from tests.support.introspection import collection_of, rich_schema, schema_of

pytestmark = pytest.mark.unit


# ----------------------------------------------------------------- helpers


@pytest.fixture
async def scratch_db():
    async with scratch_database("intro") as database:
        yield database


@pytest.fixture
def make_collection(scratch_db):
    async def make(name: str, docs):
        collection = scratch_db[name]
        await collection.insert_many(list(docs))
        return collection

    return make


@pytest.fixture
def build(scratch_db):
    """Build and initialise classes (instances need an initialised class)."""

    async def build_all(*collections, **kwargs):
        classes = builder.build_documents(schema_of(*collections), **kwargs)
        await init_on(scratch_db, *classes.values(), skip_indexes=True)
        return classes

    return build_all


@pytest.fixture
def one(build):
    async def build_one(*fields, name="things", **kwargs):
        return (await build(collection_of(name, *fields, **kwargs)))[name]

    return build_one


# ------------------------------------------------------------ what is built


def test_builds_documents_for_real_collections_only():
    classes = builder.build_documents(rich_schema())
    assert set(classes) == {"orders"}


def test_built_classes_are_marked_and_named_deterministically():
    classes = builder.build_documents(rich_schema())
    orders = classes["orders"]
    assert issubclass(orders, Document)
    assert orders.__name__ == "Orders"
    assert orders.__beanie_inferred__ is True
    assert orders.Settings.name == "orders"


async def test_class_names_are_unique_and_valid(build):
    classes = await build(
        collection_of("order_items"),
        collection_of("orderItems"),
        collection_of("2024_logs"),
        collection_of("class"),
    )
    names = [cls.__name__ for cls in classes.values()]
    assert len(set(names)) == 4
    assert all(name.isidentifier() for name in names)


def test_only_and_exclude():
    schema = schema_of(
        collection_of("alpha"),
        collection_of("beta"),
        collection_of("gamma"),
    )
    assert set(
        builder.build_documents(schema, only=[Name("alpha"), Name("beta")])
    ) == {
        "alpha",
        "beta",
    }
    assert set(builder.build_documents(schema, exclude=[Name("beta")])) == {
        "alpha",
        "gamma",
    }
    assert set(builder.build_documents(schema, only=[Prefix("al")])) == {
        "alpha"
    }


def test_building_twice_gives_equivalent_classes():
    first = builder.build_documents(rich_schema())["orders"]
    second = builder.build_documents(rich_schema())["orders"]
    assert first is not second
    assert first.__name__ == second.__name__
    assert list(first.model_fields) == list(second.model_fields)


async def test_build_documents_does_not_pollute_or_overwrite_docs_registry(
    scratch_db,
):
    class Account(Document):
        email: str

        class Settings:
            name = "app_accounts"

    await init_on(scratch_db, Account)
    assert DocsRegistry.evaluate_fr(ForwardRef("Account")) is Account

    schema = schema_of(
        collection_of(
            "account",
            FieldSchema("name", (Scalar("string"),), required=True),
        ),
        collection_of(
            "invoice",
            FieldSchema(
                "account",
                (Scalar("dbPointer"),),
                required=True,
                hints=Hints(ref_collection="account"),
            ),
        ),
    )
    built = builder.build_documents(schema)

    assert DocsRegistry.evaluate_fr(ForwardRef("Account")) is Account
    with pytest.raises(LinkTargetNotListedError):
        DocsRegistry.evaluate_fr(ForwardRef("Invoice"))

    link_annotation = built["invoice"].model_fields["account"].annotation
    assert get_origin(link_annotation) is Link
    assert get_args(link_annotation) == (built["account"],)


def test_build_documents_resolves_mutual_links_without_docs_registry():
    schema = schema_of(
        collection_of(
            "department",
            FieldSchema(
                "lead",
                (Scalar("dbPointer"),),
                hints=Hints(ref_collection="employee"),
            ),
        ),
        collection_of(
            "employee",
            FieldSchema(
                "department",
                (Scalar("dbPointer"),),
                hints=Hints(ref_collection="department"),
            ),
        ),
    )
    built = builder.build_documents(schema)

    with pytest.raises(LinkTargetNotListedError):
        DocsRegistry.evaluate_fr(ForwardRef("Department"))
    with pytest.raises(LinkTargetNotListedError):
        DocsRegistry.evaluate_fr(ForwardRef("Employee"))

    lead_args = get_args(built["department"].model_fields["lead"].annotation)
    lead_link = next(arg for arg in lead_args if get_origin(arg) is Link)
    assert get_args(lead_link) == (built["employee"],)

    dept_args = get_args(
        built["employee"].model_fields["department"].annotation
    )
    dept_link = next(arg for arg in dept_args if get_origin(arg) is Link)
    assert get_args(dept_link) == (built["department"],)


def test_build_documents_resolves_array_and_nested_links_without_docs_registry():
    schema = schema_of(
        collection_of(
            "member",
            FieldSchema("name", (Scalar("string"),), required=True),
        ),
        collection_of(
            "team",
            FieldSchema(
                "members",
                (ArrayType(items=(Scalar("dbPointer"),)),),
                required=True,
                hints=Hints(ref_collection="member"),
            ),
            FieldSchema(
                "audit",
                (
                    ObjectType(
                        fields=(
                            FieldSchema(
                                "reviewer",
                                (Scalar("dbPointer"),),
                                required=True,
                                hints=Hints(ref_collection="member"),
                            ),
                        )
                    ),
                ),
                required=True,
            ),
        ),
    )
    built = builder.build_documents(schema)

    with pytest.raises(LinkTargetNotListedError):
        DocsRegistry.evaluate_fr(ForwardRef("Member"))
    with pytest.raises(LinkTargetNotListedError):
        DocsRegistry.evaluate_fr(ForwardRef("Team"))

    members_annotation = built["team"].model_fields["members"].annotation
    assert get_origin(members_annotation) is list
    member_link = get_args(members_annotation)[0]
    assert get_origin(member_link) is Link
    assert get_args(member_link) == (built["member"],)

    audit_model = built["team"].model_fields["audit"].annotation
    reviewer_annotation = audit_model.model_fields["reviewer"].annotation
    assert get_origin(reviewer_annotation) is Link
    assert get_args(reviewer_annotation) == (built["member"],)


# ----------------------------------------------------------------- fields


async def test_required_optional_and_nullable_fields(one):
    model = await one(
        FieldSchema("req", (Scalar("string"),), required=True),
        FieldSchema("opt", (Scalar("int"),), presence=0.5),
        FieldSchema("nul", (Scalar("int"),), nullable=True),
    )
    with pytest.raises(ValidationError):
        model.model_validate({})
    ok = model.model_validate({"req": "hello"})
    assert ok.opt is None
    assert ok.nul is None
    assert model.model_validate({"req": "hello", "nul": None}).nul is None
    assert model.model_validate({"req": "hello", "opt": 3}).opt == 3
    with pytest.raises(ValidationError):
        model.model_validate({"req": "hello", "opt": "not a number"})


async def test_inferred_fields_are_not_required_by_default(one):
    model = await one(FieldSchema("title", (Scalar("string"),)))
    assert model.model_validate({}).title is None


async def test_unknown_fields_survive_a_round_trip(one):
    model = await one(FieldSchema("count", (Scalar("int"),)))
    loaded = model.model_validate({"count": 1, "surprise": {"deep": [1, 2]}})
    assert loaded.model_dump()["surprise"] == {"deep": [1, 2]}


async def test_type_unions_accept_every_alternative(one):
    model = await one(FieldSchema("code", (Scalar("int"), Scalar("string"))))
    assert model.model_validate({"code": 1}).code == 1
    assert model.model_validate({"code": "x"}).code == "x"


async def test_int_is_not_silently_turned_into_a_float(one):
    model = await one(FieldSchema("amount", (Scalar("int"), Scalar("double"))))
    value = model.model_validate({"amount": 3}).amount
    assert value == 3
    assert isinstance(value, int)
    assert model.model_validate({"amount": 2.5}).amount == pytest.approx(2.5)


@pytest.mark.parametrize(
    "scalar,value",
    [
        (Scalar("string"), "x"),
        (Scalar("int"), 1),
        (Scalar("long"), 2**40),
        (Scalar("double"), 1.5),
        (Scalar("bool"), True),
        (Scalar("objectId"), ObjectId()),
        (Scalar("decimal"), Decimal128("1.5")),
        (Scalar("decimal"), decimal.Decimal("1.5")),
        (Scalar("binData", 0), b"abc"),
        (Scalar("binData", 4), uuid.uuid4()),
        (Scalar("regex"), Regex("a.*")),
        (Scalar("regex"), re.compile(r"a.*")),
        (Scalar("timestamp"), Timestamp(1, 1)),
        (Scalar("unknown"), object()),
        (AnyType(), {"anything": [1, "x"]}),
    ],
)
async def test_decoded_bson_values_validate(scalar, value, one):
    model = await one(FieldSchema("payload", (scalar,)))
    assert model.model_validate({"payload": value}).payload is not None


async def test_dates_accept_datetimes(one):
    model = await one(FieldSchema("created", (Scalar("date"),)))
    now = datetime.datetime(2026, 1, 1, 12, 0, 0)
    assert model.model_validate({"created": now}).created == now


async def test_nested_objects_and_arrays(one):
    inner = ObjectType(
        fields=(
            FieldSchema("sku", (Scalar("string"),), required=True),
            FieldSchema("qty", (Scalar("int"),)),
        )
    )
    model = await one(
        FieldSchema("rows", (ArrayType((inner,)),)),
        FieldSchema("matrix", (ArrayType((ArrayType((Scalar("int"),)),)),)),
    )
    loaded = model.model_validate(
        {"rows": [{"sku": "a", "qty": 1}], "matrix": [[1, 2], [3]]}
    )
    assert loaded.rows[0].sku == "a"
    assert loaded.matrix == [[1, 2], [3]]
    with pytest.raises(ValidationError):
        model.model_validate({"rows": [{"qty": 1}]})


async def test_null_array_elements_are_allowed(one):
    model = await one(
        FieldSchema("scores", (ArrayType((Scalar("int"), Scalar("null"))),))
    )
    assert model.model_validate({"scores": [1, None]}).scores == [1, None]


async def test_dynamic_keys_become_a_mapping(one):
    tags = ObjectType(
        fields=(),
        dynamic_keys=DynamicKeys(
            key_pattern="^[0-9a-f]{24}$", value_types=(Scalar("string"),)
        ),
    )
    model = await one(FieldSchema("tags", (tags,)))
    loaded = model.model_validate({"tags": {"a" * 24: "x", "b" * 24: "y"}})
    assert loaded.tags == {"a" * 24: "x", "b" * 24: "y"}
    with pytest.raises(ValidationError):
        model.model_validate({"tags": {"a" * 24: 1}})


# ----------------------------------------------------------------- naming


async def test_invalid_keys_get_aliases_and_dump_back_to_the_original_key(one):
    model = await one(
        FieldSchema("first-name", (Scalar("string"),)),
        FieldSchema("class", (Scalar("string"),)),
        FieldSchema("save", (Scalar("string"),)),
        FieldSchema("2fa", (Scalar("bool"),)),
    )
    loaded = model.model_validate(
        {"first-name": "a", "class": "b", "save": "c", "2fa": True}
    )
    dumped = loaded.model_dump(by_alias=True)
    for key, value in {
        "first-name": "a",
        "class": "b",
        "save": "c",
        "2fa": True,
    }.items():
        assert dumped[key] == value


# ---------------------------------------------------------------------- _id


async def test_object_id_is_the_default_id_type(one):
    model = await one(FieldSchema("count", (Scalar("int"),)))
    assert model.model_validate({"count": 1}).id is None


async def test_custom_id_types_are_declared(one):
    model = await one(
        FieldSchema("count", (Scalar("int"),)), id_type=(Scalar("string"),)
    )
    assert model.model_validate({"_id": "custom"}).id == "custom"
    with pytest.raises(ValidationError):
        model.model_validate({"_id": ObjectId()})


# ----------------------------------------------------------------- indexes


async def test_indexes_are_translated_without_the_implicit_id_index(one):
    model = await one(
        FieldSchema("alpha", (Scalar("int"),)),
        FieldSchema("beta", (Scalar("int"),)),
        indexes=(
            IndexSpec(name="_id_", keys=(("_id", 1),)),
            IndexSpec(
                name="alpha_1_beta_-1",
                keys=(("alpha", 1), ("beta", -1)),
                unique=True,
            ),
            IndexSpec(
                name="ttl", keys=(("alpha", 1),), expire_after_seconds=60
            ),
        ),
    )
    indexes = {i.document["name"]: i.document for i in model.Settings.indexes}
    assert set(indexes) == {"alpha_1_beta_-1", "ttl"}
    assert indexes["alpha_1_beta_-1"]["unique"] is True
    assert indexes["ttl"]["expireAfterSeconds"] == 60


# ------------------------------------------------ enums and sensitive hints


async def test_enum_hints_are_ignored_unless_requested(one, build):
    field = FieldSchema(
        "status",
        (Scalar("string"),),
        hints=Hints(enum_values=("new", "paid")),
    )
    loose = await one(field)
    assert loose.model_validate({"status": "anything"}).status == "anything"
    strict = (await build(collection_of("things", field), enums=True))[
        "things"
    ]
    assert strict.model_validate({"status": "new"}).status == "new"
    with pytest.raises(ValidationError):
        strict.model_validate({"status": "anything"})


# --------------------------------------------------- against a live database


def _seeded_docs():
    return [
        {
            "_id": ObjectId(),
            "status": "new",
            "total": Decimal128("10.50"),
            "created": datetime.datetime(2026, 1, 1),
            "items": [{"sku": "a", "qty": 1}, {"sku": "b", "qty": 2}],
            "mixed": 1,
            "legacy-field": {"deep": [1, 2, 3]},
        },
        {
            "_id": ObjectId(),
            "status": "paid",
            "total": Decimal128("3.00"),
            "created": datetime.datetime(2026, 2, 1),
            "items": [],
            "mixed": "text",
            "note": None,
        },
        {"_id": ObjectId(), "status": "new", "extra_only_here": [1, "x"]},
    ]


async def _build_for(scratch_db, name):
    inferred = await inspect_collection(
        scratch_db, name, options=SampleOptions(strategy="full")
    )
    classes = builder.build_documents(schema_of(inferred))
    await init_on(scratch_db, *classes.values(), skip_indexes=True)
    return classes[name]


async def test_every_stored_document_loads_through_the_built_class(
    make_collection, scratch_db
):
    await make_collection("orders", _seeded_docs())
    model = await _build_for(scratch_db, "orders")
    loaded = await model.find_all().to_list()
    assert len(loaded) == 3


async def test_saving_loaded_documents_loses_no_data(
    make_collection, scratch_db
):
    collection = await make_collection("orders", _seeded_docs())
    before = {d["_id"]: d async for d in collection.find()}
    model = await _build_for(scratch_db, "orders")
    for document in await model.find_all().to_list():
        await document.save()
    after = {d["_id"]: d async for d in collection.find()}

    assert set(before) == set(after)
    for doc_id, old in before.items():
        new = after[doc_id]
        for key, value in old.items():
            assert new[key] == value, f"{key} changed in {doc_id}"
        for key in set(new) - set(old):
            assert new[key] is None, f"unexpected new value for {key}"


async def test_initialising_built_classes_does_not_touch_indexes(
    make_collection, scratch_db
):
    collection = await make_collection("orders", _seeded_docs())
    await collection.create_index("status", name="by_status")
    await collection.create_index("total", name="by_total")
    before = await collection.index_information()
    await _build_for(scratch_db, "orders")
    assert await collection.index_information() == before


async def test_building_and_initialising_twice_works(
    make_collection, scratch_db
):
    await make_collection("orders", _seeded_docs())
    first = await _build_for(scratch_db, "orders")
    second = await _build_for(scratch_db, "orders")
    assert first is not second
    assert len(await second.find_all().to_list()) == 3


async def test_links_found_in_the_data_are_opened_by_the_built_classes(
    make_collection, scratch_db
):
    await make_collection(
        "customers", [{"_id": i, "name": f"c{i}"} for i in (1, 2)]
    )
    await make_collection(
        "orders",
        [
            {
                "total": 5,
                "customer": DBRef("customers", 1),
                "friends": [DBRef("customers", 2)],
            },
            {"total": 7, "customer": DBRef("customers", 2), "friends": []},
        ],
    )
    schema = await inspect_database(
        scratch_db, options=SampleOptions(strategy="full")
    )
    classes = builder.build_documents(schema)
    await init_on(scratch_db, *classes.values(), skip_indexes=True)
    orders = classes["orders"]
    found = await orders.find(
        orders.total == 5, fetch_links=True
    ).first_or_none()
    assert found is not None
    assert found.customer.name == "c1"
    assert [f.name for f in found.friends] == ["c2"]
    plain = await orders.find_one(orders.total == 7)
    assert plain.customer.ref.id == 2


# ----------------------------------------------------------- generic models


TItem = TypeVar("TItem")


class Box(Document, Generic[TItem]):
    item: TItem
    note: str = "note"

    class Settings:
        name = "gen_boxes"


class Tag(Document, Generic[TItem]):
    value: TItem


IntBox = Box[int]
StrBox = Box[str]


def _describe_data(*models):
    return describe_models(list(models)).data


def _entry(description, name):
    return next(m for m in description["models"] if m["class"] == name)


def test_a_parametrized_generic_has_a_plain_name_and_its_arguments():
    found = _entry(_describe_data(IntBox), "Box_int")
    assert found["generic"] == {
        "name": "Box[int]",
        "origin": "Box",
        "args": [{"k": "int"}],
    }
    assert found["collection"] == "gen_boxes"


def test_the_arguments_change_the_fingerprint():
    one_fp = describe_models([IntBox]).fingerprint
    two_fp = describe_models([StrBox]).fingerprint
    assert one_fp != two_fp


def test_two_arguments_of_one_origin_are_two_models():
    names = {m["class"] for m in _describe_data(IntBox, StrBox)["models"]}
    assert names == {"Box_int", "Box_str"}


def test_an_argument_that_is_a_list_is_part_of_the_name():
    found = _entry(_describe_data(Tag[list[int]]), "Tag_list_int")
    assert found["generic"]["args"] == [{"k": "list", "of": {"k": "int"}}]


def test_a_generic_that_is_not_parametrized_is_listed_as_custom():
    found = describe_models([Box, IntBox]).custom
    assert [c.where for c in found] == ["Box.item"]


def test_a_generic_with_a_free_variable_is_listed_with_the_others():
    found = describe_models([Tag[int], Box]).custom
    assert "Box.item" in [c.where for c in found]


def test_the_drift_check_names_a_different_argument():
    admin = _describe_data(IntBox)
    image = copy.deepcopy(admin)
    _entry(image, "Box_int")["generic"]["args"] = [{"k": "str"}]
    lines = compare_descriptions(admin, image)
    assert any(x.startswith("Box_int:") and "generic" in x for x in lines)


# ------------------------------------------------------- model annotations


def _convert(annotation):
    return _AnnotationConverter().annotation(annotation)


@pytest.mark.parametrize(
    "annotation, scalar",
    [
        (bool, Scalar("bool")),
        (int, Scalar("int")),
        (float, Scalar("double")),
        (str, Scalar("string")),
        (ObjectId, Scalar("objectId")),
        (datetime.datetime, Scalar("date")),
        (datetime.date, Scalar("date")),
        (decimal.Decimal, Scalar("decimal")),
        (Decimal128, Scalar("decimal")),
        (uuid.UUID, Scalar("binData", 4)),
        (Binary, Scalar("binData")),
        (bytes, Scalar("binData", 0)),
        (bytearray, Scalar("binData", 0)),
        (re.Pattern, Scalar("regex")),
        (DBRef, Scalar("dbPointer")),
    ],
)
def test_a_plain_class_is_one_scalar(annotation, scalar):
    converted = _convert(annotation)
    assert converted.types == [scalar]
    assert converted.nullable is False


def test_annotated_is_unwrapped():
    assert _convert(Annotated[str, "note"]).types == [Scalar("string")]


@pytest.mark.parametrize("annotation", [Any, object])
def test_any_and_object_are_any(annotation):
    assert _convert(annotation).types == [AnyType()]


def test_none_alone_is_only_nullable():
    converted = _convert(None)
    assert converted.types == []
    assert converted.nullable is True


@pytest.mark.parametrize(
    "annotation",
    [
        Optional.__getitem__(int),
        operator.getitem(Union, (int, None)),
        int | None,
    ],
)
def test_an_optional_is_the_type_and_nullable(annotation):
    converted = _convert(annotation)
    assert converted.types == [Scalar("int")]
    assert converted.nullable is True


def test_a_union_of_two_types_has_both_and_no_enum_values():
    converted = _convert(Literal["a", "b"] | int)
    assert converted.types == [
        Scalar("string"),
        Scalar("string"),
        Scalar("int"),
    ]
    assert converted.enum_values is None


def test_a_literal_of_text_keeps_its_sorted_values():
    converted = _convert(Literal["b", "a"])
    assert converted.types == [Scalar("string"), Scalar("string")]
    assert converted.enum_values == ("a", "b")


def test_a_literal_of_mixed_values_has_each_kind():
    converted = _convert(Literal[True, 3, "x", None])
    assert converted.types == [Scalar("bool"), Scalar("int"), Scalar("string")]
    assert converted.nullable is True
    assert converted.enum_values == ("x",)


class Color(enum.Enum):
    red = "red"
    blue = "blue"


class Level(enum.Enum):
    low = 1
    high = 2


class Flag(enum.Enum):
    on = True


def test_an_enum_of_text_has_its_values():
    converted = _convert(Color)
    assert converted.types == [Scalar("string"), Scalar("string")]
    assert converted.enum_values == ("blue", "red")


def test_an_enum_of_numbers_has_int_and_no_values():
    converted = _convert(Level)
    assert converted.types == [Scalar("int"), Scalar("int")]
    assert converted.enum_values is None


def test_an_enum_of_booleans_is_bool():
    assert _convert(Flag).types == [Scalar("bool")]


def test_a_dict_has_dynamic_keys_of_its_value_type():
    converted = _convert(dict[str, int])
    assert converted.types == [
        ObjectType(fields=(), dynamic_keys=DynamicKeys(None, (Scalar("int"),)))
    ]


def test_a_dict_without_arguments_has_dynamic_keys_of_any_type():
    converted = _convert(dict)
    assert converted.types == [
        ObjectType(fields=(), dynamic_keys=DynamicKeys(None, ()))
    ]


def test_a_dict_with_one_argument_holds_any():
    converted = _convert(types.GenericAlias(dict, (str,)))
    assert converted.types[0].dynamic_keys.value_types == (AnyType(),)


@pytest.mark.parametrize("annotation", [list[str], set[str], tuple[str, ...]])
def test_a_sequence_is_an_array_of_its_items(annotation):
    assert _convert(annotation).types == [ArrayType(items=(Scalar("string"),))]


def test_a_fixed_tuple_keeps_every_item_type():
    assert _convert(tuple[int, str]).types == [
        ArrayType(items=(Scalar("int"), Scalar("string")))
    ]
    assert _convert(tuple[int, str | None]).types == [
        ArrayType(items=(Scalar("int"), Scalar("string"), Scalar("null")))
    ]
    assert _convert(tuple[int, int, str]).types == [
        ArrayType(items=(Scalar("int"), Scalar("string")))
    ]
    assert _convert(tuple[()]).types == [ArrayType(items=())]


def test_from_models_keeps_all_types_of_a_fixed_tuple_field():
    class CoordinateRecord(Document):
        pair: tuple[int, str]

        class Settings:
            name = "coordinate_records"

    schema = from_models([CoordinateRecord])
    field = schema.collections[0].root.fields[0]
    assert field.name == "pair"
    assert field.types == (ArrayType(items=(Scalar("int"), Scalar("string"))),)


def test_an_array_of_optional_items_has_null_among_the_items():
    converted = _convert(list[int | None])
    assert converted.types == [
        ArrayType(items=(Scalar("int"), Scalar("null")))
    ]


def test_a_bare_sequence_is_an_array_without_item_types():
    for annotation in (list, set, tuple):
        assert _convert(annotation).types == [ArrayType(items=())]


def test_a_sequence_of_links_carries_the_collection_of_the_target():
    class AuthorTarget(Document):
        name: str

        class Settings:
            name = "annotation_targets"

    converted = _convert(list[Link[AuthorTarget]])
    assert converted.types == [ArrayType(items=(Scalar("dbPointer"),))]
    assert converted.ref == "annotation_targets"


def test_a_link_is_a_pointer_with_its_collection():
    class PublisherTarget(Document):
        name: str

        class Settings:
            name = "annotation_publishers"

    converted = _convert(Link[PublisherTarget])
    assert converted.types == [Scalar("dbPointer")]
    assert converted.ref == "annotation_publishers"


def test_a_link_to_a_plain_model_has_no_collection():
    class ContactPart(BaseModel):
        name: str

    converted = _convert(Link[ContactPart])
    assert converted.types == [Scalar("dbPointer")]
    assert converted.ref is None


def test_a_backlink_is_skipped():
    class OwnerTarget(Document):
        name: str

    assert _convert(BackLink[OwnerTarget]).skip is True


def test_a_nested_model_is_an_object_with_its_fields():
    class AddressPart(BaseModel):
        city: str

    converted = _convert(AddressPart)
    (inner,) = converted.types
    assert isinstance(inner, ObjectType)
    assert [f.name for f in inner.fields] == ["city"]


def test_a_model_that_contains_itself_stops_at_any():
    class TreeNodePart(BaseModel):
        child: "TreeNodePart | None" = None

    TreeNodePart.model_rebuild()
    (node,) = _convert(TreeNodePart).types
    child = node.fields[0]
    assert child.nullable is True
    assert child.types == (AnyType(),)


def test_an_unknown_class_and_a_non_class_are_any():
    class OddObject:
        pass

    assert _convert(OddObject).types == [AnyType()]
    assert _convert(TypeVar("T")).types == [AnyType()]


def test_an_optional_unknown_class_is_any_and_nullable():
    class PlainCarrier:
        pass

    converted = _convert(Optional.__getitem__(PlainCarrier))
    assert converted.types == [AnyType()]
    assert converted.nullable is True


class Pet(Document):
    name: str
    tags: list[str] = []
    nick: str | None = None


def test_a_model_field_keeps_its_nullable_and_required_flags():
    (collection,) = from_models([Pet]).collections
    fields = {f.name: f for f in collection.root.fields}
    assert fields["name"].required is True
    assert fields["nick"].nullable is True
    assert fields["nick"].required is False
    assert fields["tags"].types == (ArrayType(items=(Scalar("string"),)),)
