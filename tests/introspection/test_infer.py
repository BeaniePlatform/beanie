"""Unit tests for type inference, top-level field limits during merge,
and shared-collection union models."""

import copy
import datetime
import decimal
import re
import uuid

import pytest
from bson import (
    Binary,
    Code,
    DBRef,
    Decimal128,
    Int64,
    MaxKey,
    MinKey,
    ObjectId,
    Regex,
    Timestamp,
)

from beanie import Document
from beanie.platform.introspection._description import describe_models
from beanie.platform.introspection._drift import compare_descriptions
from beanie.platform.introspection._import import import_documents
from beanie.platform.introspection._infer import (
    CollectionAccumulator,
    InferConfig,
    scalar_type,
)
from beanie.platform.introspection._ir import (
    AnyType,
    ArrayType,
    ObjectType,
    Scalar,
)

pytestmark = pytest.mark.unit


def infer(docs, *, complete=False, config=None):
    acc = CollectionAccumulator(config)
    for doc in docs:
        acc.add(doc)
    return acc.finalize(complete=complete)


def field_named(shape, name):
    found = shape.root.field(name)
    assert found is not None, f"field {name!r} not inferred"
    return found


@pytest.mark.parametrize(
    "value,expected",
    [
        (1.5, Scalar("double")),
        ("x", Scalar("string")),
        (True, Scalar("bool")),
        (False, Scalar("bool")),
        (0, Scalar("int")),
        (2**31 - 1, Scalar("int")),
        (-(2**31), Scalar("int")),
        (2**31, Scalar("long")),
        (-(2**31) - 1, Scalar("long")),
        (Int64(5), Scalar("long")),
        (ObjectId(), Scalar("objectId")),
        (datetime.datetime(2026, 1, 1), Scalar("date")),
        (Decimal128("1.5"), Scalar("decimal")),
        (decimal.Decimal("1.5"), Scalar("decimal")),
        (b"abc", Scalar("binData", 0)),
        (Binary(b"abc", 4), Scalar("binData", 4)),
        (Binary(b"abc", 128), Scalar("binData", 128)),
        (uuid.uuid4(), Scalar("binData", 4)),
        (Regex("a.*"), Scalar("regex")),
        (re.compile(r"a.*"), Scalar("regex")),
        (Timestamp(1, 1), Scalar("timestamp")),
        (MinKey(), Scalar("minKey")),
        (MaxKey(), Scalar("maxKey")),
        (Code("x"), Scalar("javascript")),
        (DBRef("c", 1), Scalar("dbPointer")),
        (object(), Scalar("unknown")),
    ],
)
def test_scalar_type(value, expected):
    assert scalar_type(value) == expected


def test_bool_is_not_an_int():
    assert scalar_type(True) != scalar_type(1)


def test_document_count():
    acc = CollectionAccumulator()
    assert acc.documents == 0
    acc.add({"count": 1})
    acc.add({})
    assert acc.documents == 2


def test_empty_accumulator():
    shape = CollectionAccumulator().finalize()
    assert shape.documents == 0
    assert shape.root == ObjectType(fields=())
    assert shape.id_type == ()
    assert shape.notes == ()


def test_id_is_split_out_of_the_root():
    shape = infer(
        [{"_id": ObjectId(), "count": 1}, {"_id": ObjectId(), "count": 2}]
    )
    assert shape.id_type == (Scalar("objectId"),)
    assert shape.root.field("_id") is None
    assert field_named(shape, "count").types == (Scalar("int"),)


def test_mixed_id_types_become_a_union():
    shape = infer([{"_id": ObjectId()}, {"_id": "custom"}, {"_id": 7}])
    assert set(shape.id_type) == {
        Scalar("objectId"),
        Scalar("string"),
        Scalar("int"),
    }


def test_presence_is_a_fraction_of_documents():
    shape = infer([{"count": 1}, {"count": 2}, {}, {"count": 3}])
    assert field_named(shape, "count").presence == pytest.approx(0.75)


def test_required_needs_a_complete_scan():
    docs = [{"count": 1}, {"count": 2}]
    assert field_named(infer(docs, complete=True), "count").required is True
    assert field_named(infer(docs, complete=False), "count").required is False


def test_missing_field_is_never_required():
    shape = infer([{"count": 1}, {}], complete=True)
    assert field_named(shape, "count").required is False


def test_null_makes_a_field_nullable_and_not_required():
    shape = infer([{"count": 1}, {"count": None}], complete=True)
    found = field_named(shape, "count")
    assert found.nullable is True
    assert found.required is False
    assert found.types == (Scalar("int"),)
    assert found.presence == pytest.approx(1.0)


def test_field_that_is_only_null_is_any_and_nullable():
    found = field_named(infer([{"note": None}, {"note": None}]), "note")
    assert found.nullable is True
    assert found.types == (AnyType(),)


def test_mixed_types_are_a_union_not_any():
    shape = infer([{"val": 1}, {"val": "x"}, {"val": 2.5}, {"val": 3}])
    assert set(field_named(shape, "val").types) == {
        Scalar("int"),
        Scalar("string"),
        Scalar("double"),
    }


def test_binary_subtypes_are_kept_apart():
    shape = infer([{"blob": Binary(b"x", 4)}, {"blob": b"y"}])
    assert set(field_named(shape, "blob").types) == {
        Scalar("binData", 4),
        Scalar("binData", 0),
    }


def test_nested_object_presence_is_relative_to_its_parent():
    shape = infer(
        [
            {"user": {"name": "a", "age": 1}},
            {"user": {"name": "b"}},
            {"other": 1},
        ]
    )
    user = field_named(shape, "user")
    assert user.presence == pytest.approx(2 / 3)
    (user_type,) = user.types
    assert isinstance(user_type, ObjectType)
    name, age = user_type.field("name"), user_type.field("age")
    assert name is not None
    assert age is not None
    assert name.presence == pytest.approx(1.0)
    assert age.presence == pytest.approx(0.5)


def test_field_holding_object_and_scalar_is_a_union():
    shape = infer([{"entry": {"x": 1}}, {"entry": "text"}])
    types = field_named(shape, "entry").types
    assert Scalar("string") in types
    assert any(isinstance(t, ObjectType) for t in types)


def test_array_element_types_are_a_union():
    shape = infer([{"items": [1, 2]}, {"items": ["x", 1.5]}])
    (array,) = field_named(shape, "items").types
    assert isinstance(array, ArrayType)
    assert set(array.items) == {
        Scalar("int"),
        Scalar("string"),
        Scalar("double"),
    }


def test_empty_arrays_have_unknown_items():
    (array,) = field_named(
        infer([{"items": []}, {"items": []}]), "items"
    ).types
    assert array == ArrayType(items=())


def test_null_array_elements_are_recorded():
    (array,) = field_named(infer([{"items": [1, None]}]), "items").types
    assert isinstance(array, ArrayType)
    assert set(array.items) == {Scalar("int"), Scalar("null")}


def test_array_of_objects_presence_is_relative_to_elements():
    shape = infer(
        [
            {"items": [{"sku": 1, "note": 2}, {"sku": 3}]},
            {"items": [{"sku": 4}]},
        ]
    )
    (array,) = field_named(shape, "items").types
    assert isinstance(array, ArrayType)
    (element,) = array.items
    assert isinstance(element, ObjectType)
    sku, note = element.field("sku"), element.field("note")
    assert sku is not None
    assert note is not None
    assert sku.presence == pytest.approx(1.0)
    assert note.presence == pytest.approx(1 / 3)


def test_nested_arrays():
    (outer,) = field_named(infer([{"grid": [[1, 2], [3]]}]), "grid").types
    assert isinstance(outer, ArrayType)
    (inner,) = outer.items
    assert inner == ArrayType(items=(Scalar("int"),))


def test_tuples_are_treated_as_arrays():
    (array,) = field_named(infer([{"pair": (1, 2)}]), "pair").types
    assert array == ArrayType(items=(Scalar("int"),))


def test_depth_limit_turns_deeper_values_into_any():
    doc = {"level1": {"level2": {"level3": {"leaf": 1}}}}
    shape = infer([doc], config=InferConfig(max_depth=2))
    (level1,) = field_named(shape, "level1").types
    assert isinstance(level1, ObjectType)
    level2 = level1.field("level2")
    assert level2 is not None
    (level2_type,) = level2.types
    assert isinstance(level2_type, ObjectType)
    level3 = level2_type.field("level3")
    assert level3 is not None
    assert level3.types == (AnyType(),)
    assert any("max_depth" in note for note in shape.notes)


def test_scalars_at_the_depth_limit_are_kept():
    shape = infer([{"outer": {"inner": 1}}], config=InferConfig(max_depth=2))
    (outer,) = field_named(shape, "outer").types
    assert isinstance(outer, ObjectType)
    inner = outer.field("inner")
    assert inner is not None
    assert inner.types == (Scalar("int"),)
    assert shape.notes == ()


def make_map_doc(index, keys_per_doc=10):
    return {
        "tags": {ObjectId().binary.hex(): "v" for _ in range(keys_per_doc)},
        "seq": index,
    }


def test_map_like_objects_collapse_into_dynamic_keys():
    shape = infer([make_map_doc(n) for n in range(40)])
    (tags,) = field_named(shape, "tags").types
    assert isinstance(tags, ObjectType)
    assert tags.fields == ()
    assert tags.dynamic_keys is not None
    assert tags.dynamic_keys.key_pattern == "^[0-9a-f]{24}$"
    assert tags.dynamic_keys.value_types == (Scalar("string"),)
    assert any("map" in note for note in shape.notes)


@pytest.mark.parametrize(
    "key_factory,pattern",
    [
        (lambda i: str(i), "^[0-9]+$"),
        (
            lambda i: (
                datetime.date(2000, 1, 1) + datetime.timedelta(days=i)
            ).isoformat(),
            "^[0-9]{4}-[0-9]{2}-[0-9]{2}$",
        ),
        (
            lambda i: str(uuid.uuid4()),
            "^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
        ),
        (lambda i: f"user-{i}", None),
    ],
)
def test_dynamic_key_pattern_detection(key_factory, pattern):
    docs = [
        {"mapping": {key_factory(i * 10 + j): 1 for j in range(10)}}
        for i in range(40)
    ]
    (mapping,) = field_named(infer(docs), "mapping").types
    assert isinstance(mapping, ObjectType)
    assert mapping.dynamic_keys is not None
    assert mapping.dynamic_keys.key_pattern == pattern


def test_stable_wide_objects_are_not_collapsed():
    keys = [f"col_{i}" for i in range(80)]
    docs = [{"wide": dict.fromkeys(keys, 1)} for _ in range(100)]
    (wide,) = field_named(infer(docs), "wide").types
    assert isinstance(wide, ObjectType)
    assert wide.dynamic_keys is None
    assert len(wide.fields) == 80


def test_hard_width_cap_collapses_even_a_single_document():
    config = InferConfig(max_fields_per_object=10)
    doc = {"big": {f"k{i}": i for i in range(50)}}
    shape = infer([doc], config=config)
    (big,) = field_named(shape, "big").types
    assert isinstance(big, ObjectType)
    assert big.dynamic_keys is not None
    assert big.dynamic_keys.value_types == (Scalar("int"),)


def test_dynamic_values_keep_their_union_of_types():
    docs = [
        {
            "mapping": {
                ObjectId().binary.hex(): 1 if j % 2 else "x" for j in range(10)
            }
        }
        for _ in range(40)
    ]
    (mapping,) = field_named(infer(docs), "mapping").types
    assert isinstance(mapping, ObjectType)
    assert mapping.dynamic_keys is not None
    assert set(mapping.dynamic_keys.value_types) == {
        Scalar("int"),
        Scalar("string"),
    }


def varied_docs():
    return [
        {"_id": 1, "val": 1, "sub": {"x": "s", "y": [1, 2]}},
        {"_id": 2, "val": "t", "note": None},
        {"_id": ObjectId(), "sub": {"x": "u"}, "rows": [{"k": 1}, {"k": "z"}]},
        {"_id": 4, "val": 2.5, "sub": None, "rows": []},
        {"_id": 5},
    ]


def test_merge_equals_inferring_everything_at_once():
    docs = varied_docs()
    whole = infer(docs, complete=True)
    for split in range(len(docs) + 1):
        left, right = CollectionAccumulator(), CollectionAccumulator()
        for doc in docs[:split]:
            left.add(doc)
        for doc in docs[split:]:
            right.add(doc)
        left.merge(right)
        assert left.finalize(complete=True) == whole


def test_merge_is_order_independent():
    docs = varied_docs()
    forward, backward = CollectionAccumulator(), CollectionAccumulator()
    for doc in docs:
        forward.add(doc)
    for doc in reversed(docs):
        backward.add(doc)
    assert forward.finalize(complete=True) == backward.finalize(complete=True)


def test_merging_an_empty_accumulator_changes_nothing():
    acc = CollectionAccumulator()
    for doc in varied_docs():
        acc.add(doc)
    before = acc.finalize(complete=True)
    acc.merge(CollectionAccumulator())
    assert acc.finalize(complete=True) == before
    empty = CollectionAccumulator()
    empty.merge(acc)
    assert empty.finalize(complete=True) == before


def test_merge_does_not_alias_the_other_accumulator():
    left, right = CollectionAccumulator(), CollectionAccumulator()
    right.add({"sub": {"x": 1}})
    left.merge(right)
    snapshot = left.finalize()
    right.add({"sub": {"y": "new"}, "extra": 1})
    assert left.finalize() == snapshot


def test_merge_of_map_like_objects():
    left, right = CollectionAccumulator(), CollectionAccumulator()
    for n in range(20):
        left.add(make_map_doc(n))
    for n in range(20, 40):
        right.add(make_map_doc(n))
    left.merge(right)
    (tags,) = field_named(left.finalize(), "tags").types
    assert isinstance(tags, ObjectType)
    assert tags.dynamic_keys is not None
    assert tags.dynamic_keys.key_pattern == "^[0-9a-f]{24}$"


def test_accumulator_keeps_no_document_values():
    secret = "s3cr3t-value-that-must-not-leak"
    acc = CollectionAccumulator()
    acc.add(
        {"password": secret, "nested": {"token": secret}, "items": [secret]}
    )
    shape = acc.finalize()
    assert secret not in repr(shape)


def test_input_documents_are_not_modified():
    doc = {"_id": 1, "outer": {"inner": [1, {"leaf": 2}]}}
    before = copy.deepcopy(doc)
    infer([doc])
    assert doc == before


def test_a_link_keeps_the_collection_it_points_to():
    shape = infer([{"customer": DBRef("customers", i)} for i in range(3)])
    found = field_named(shape, "customer")
    assert found.types == (Scalar("dbPointer"),)
    assert found.hints.ref_collection == "customers"


def test_a_list_of_links_points_to_the_collection_of_its_items():
    shape = infer(
        [{"customers": [DBRef("customers", 1), DBRef("customers", 2)]}]
    )
    found = field_named(shape, "customers")
    assert found.types == (ArrayType(items=(Scalar("dbPointer"),)),)
    assert found.hints.ref_collection == "customers"


def test_links_to_different_collections_name_no_target():
    shape = infer(
        [{"target": DBRef("customers", 1)}, {"target": DBRef("shops", 1)}]
    )
    assert field_named(shape, "target").hints.ref_collection is None


def test_a_field_that_is_a_link_only_sometimes_names_no_target():
    shape = infer([{"target": DBRef("customers", 1)}, {"target": "plain"}])
    assert field_named(shape, "target").hints.ref_collection is None


def test_a_link_to_another_database_names_no_target():
    shape = infer([{"target": DBRef("customers", 1, "other")}])
    assert field_named(shape, "target").hints.ref_collection is None


def test_a_missing_link_still_counts_as_a_link():
    shape = infer([{"target": DBRef("customers", 1)}, {"target": None}, {}])
    found = field_named(shape, "target")
    assert found.hints.ref_collection == "customers"
    assert found.nullable


# ------------------------------------------------------------ root field limit


def _filled_accumulator(config, first, last):
    acc = CollectionAccumulator(config)
    acc.add({f"col_{i}": i for i in range(first, last)})
    return acc


def test_merge_does_not_pass_the_limit_of_top_level_fields():
    config = InferConfig(max_fields_per_object=5)
    left = _filled_accumulator(config, 0, 4)
    right = _filled_accumulator(config, 10, 14)
    left.merge(right)
    shape = left.finalize()
    names = {field.name for field in shape.root.fields}
    assert len(names) == 5
    assert any("top-level" in note for note in shape.notes)


def test_merge_within_the_limit_keeps_every_field():
    config = InferConfig(max_fields_per_object=5)
    left = _filled_accumulator(config, 0, 2)
    right = _filled_accumulator(config, 2, 4)
    left.merge(right)
    shape = left.finalize()
    assert len(shape.root.fields) == 4
    assert not any("top-level" in note for note in shape.notes)


def test_a_key_that_is_not_a_text_is_counted_for_the_discriminator():
    acc = CollectionAccumulator()
    acc.add({1: "a", "seq": 0})
    pairs = next(iter(acc._signatures.values()))
    assert pairs["1", "a"] == 1


# --------------------------------------------------------- shared union models


class Shapes(Document):
    class Settings:
        name = "un_shapes"
        class_key = "kind_of"
        is_root = True


class Circle(Shapes):
    radius: int = 0

    class Settings:
        class_value = "circle"


class Square(Shapes):
    side: int = 0
    label: str = "sq"

    class Settings:
        class_value = "square"


def _describe(*models):
    return describe_models(list(models)).data


def _entry(description, name):
    return next(m for m in description["models"] if m["class"] == name)


def test_the_root_is_described_with_its_collection_and_key():
    root = _entry(_describe(Shapes, Circle, Square), "Shapes")
    assert root["kind"] == "root"
    assert root["collection"] == "un_shapes"
    assert root["class_key"] == "kind_of"


def test_a_member_names_its_root_and_its_own_value_in_it():
    description = _describe(Shapes, Circle, Square)
    circle = _entry(description, "Circle")
    assert circle["parent"] == "Shapes"
    assert circle["class_id"] == "circle"
    assert circle["collection"] == "un_shapes"
    assert _entry(description, "Square")["class_id"] == "square"


def test_the_members_change_the_fingerprint():
    full = describe_models([Shapes, Circle, Square]).fingerprint
    part = describe_models([Shapes, Circle]).fingerprint
    assert full != part


def test_a_plain_root_has_no_custom_field():
    assert describe_models([Shapes, Circle, Square]).custom == ()


def test_a_root_that_differs_is_named_by_the_drift_check():
    admin = _describe(Shapes, Circle, Square)
    image = copy.deepcopy(admin)
    _entry(image, "Shapes")["class_key"] = "other_key"
    _entry(image, "Circle")["class_id"] = "round"
    lines = compare_descriptions(admin, image)
    assert any(x.startswith("Shapes:") and "class_key" in x for x in lines)
    assert any(x.startswith("Circle:") and "class_id" in x for x in lines)


def test_the_import_of_modules_takes_the_union_classes_too():
    found = import_documents([__name__])
    assert {"Shapes", "Circle", "Square"}.issubset(set(found))
