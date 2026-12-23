"""Unit and contract tests for shared introspection helpers: collection
selection, BSON-to-Python scalar resolution, and IndexSpec option extraction,
plus end-to-end agreement across builder, codegen, and inspector."""

import datetime
from typing import Annotated, Any, get_args, get_origin

import pytest

from beanie import Document
from beanie._codec.types import BSON_KINDS
from beanie._rights_patterns import Name, Prefix
from beanie.exceptions import IntrospectionError
from beanie.platform.introspection import _builder, _codegen
from beanie.platform.introspection._inspector import inspect_database
from beanie.platform.introspection._ir import (
    CollectionSchema,
    FieldSchema,
    IndexSpec,
    ObjectType,
    Scalar,
)
from beanie.platform.introspection._sampler import SampleOptions
from tests.support.database import scratch_database
from tests.support.introspection import collection_of, schema_of

pytestmark = pytest.mark.unit


def _exec_generated_document(source: str) -> type[Document]:
    namespace: dict[str, Any] = {"__name__": "generated_shared_helpers"}
    exec(compile(source, "generated_shared_helpers", "exec"), namespace)
    found = [
        value
        for value in namespace.values()
        if isinstance(value, type)
        and issubclass(value, Document)
        and value is not Document
    ]
    assert len(found) == 1
    return found[0]


def test_select_collections_skips_views_and_errors_and_applies_filters():
    from beanie.platform.introspection._select import select_collections

    schema = schema_of(
        collection_of("alpha"),
        collection_of("beta"),
        CollectionSchema(
            name="summary_view",
            kind="view",
            source="inferred",
            id_type=(Scalar("objectId"),),
            root=ObjectType(fields=()),
        ),
        CollectionSchema(
            name="broken",
            kind="collection",
            source="inferred",
            id_type=(Scalar("objectId"),),
            root=ObjectType(fields=()),
            error="permission denied",
        ),
    )

    assert [c.name for c in select_collections(schema, None, ())] == [
        "alpha",
        "beta",
    ]
    assert [
        c.name for c in select_collections(schema, [Prefix("al")], ())
    ] == ["alpha"]
    assert [
        c.name for c in select_collections(schema, None, [Name("beta")])
    ] == ["alpha"]

    bad_only: Any = ["alpha"]
    with pytest.raises(IntrospectionError) as caught:
        select_collections(schema, bad_only, ())
    assert "Name or a Prefix" in str(caught.value)
    assert 'Name("alpha")' in caught.value.beanie_hint


def test_select_collection_names_skips_system_and_sorts():
    from beanie.platform.introspection._select import select_collection_names

    names = ["zeta", "system.views", "alpha", "system.profile", "beta"]
    assert select_collection_names(names, None, ()) == [
        "alpha",
        "beta",
        "zeta",
    ]
    assert select_collection_names(names, [Prefix("a")], ()) == ["alpha"]
    assert select_collection_names(names, None, [Name("beta")]) == [
        "alpha",
        "zeta",
    ]

    bad_text: Any = "alpha"
    with pytest.raises(IntrospectionError) as caught_text:
        select_collection_names(names, bad_text, ())
    assert "not one text" in str(caught_text.value)
    assert 'only=[Name("alpha")]' in caught_text.value.beanie_hint

    bad_only: Any = ["alpha"]
    with pytest.raises(IntrospectionError) as caught_only:
        select_collection_names(names, bad_only, ())
    assert "Name or a Prefix" in str(caught_only.value)
    assert 'Name("alpha")' in caught_only.value.beanie_hint

    bad_exclude: Any = ["beta"]
    with pytest.raises(IntrospectionError) as caught_exclude:
        select_collection_names(names, None, bad_exclude)
    assert "Name or a Prefix" in str(caught_exclude.value)
    assert 'Name("beta")' in caught_exclude.value.beanie_hint


async def test_inspector_builder_and_codegen_agree_on_collection_selection():
    async with scratch_database("select_agree") as database:
        await database["alpha"].insert_one({"title": "a"})
        await database["beta"].insert_one({"title": "b"})

        schema = await inspect_database(
            database,
            options=SampleOptions(strategy="full"),
            only=[Prefix("al")],
        )
        assert [c.name for c in schema.collections] == ["alpha"]

        full_schema = await inspect_database(
            database, options=SampleOptions(strategy="full")
        )
        built = _builder.build_documents(
            full_schema, only=[Prefix("al")], exclude=[Name("beta")]
        )
        source = _codegen.generate_source(
            full_schema, only=[Prefix("al")], exclude=[Name("beta")]
        )
        assert set(built) == {"alpha"}
        assert "class Alpha(Document):" in source
        assert "class Beta(Document):" not in source


def test_index_spec_options_extracts_standard_minimal_and_zero_ttl_options():
    from beanie.platform.introspection._index_options import index_spec_options

    minimal = IndexSpec(name="simple_1", keys=(("simple", 1),))
    assert index_spec_options(minimal) == {"name": "simple_1"}

    zero_ttl = IndexSpec(
        name="ttl_zero", keys=(("created", 1),), expire_after_seconds=0
    )
    assert index_spec_options(zero_ttl) == {
        "name": "ttl_zero",
        "expireAfterSeconds": 0,
    }

    rich = IndexSpec(
        name="seen_unique",
        keys=(("seen", 1),),
        unique=True,
        sparse=True,
        expire_after_seconds=3600,
        partial_filter='{"seen":{"$gt":{"$date":"2020-01-01T00:00:00Z"}}}',
        collation='{"locale":"en","strength":2}',
        options='{"hidden":true}',
    )
    options = index_spec_options(rich)
    assert set(options) == {
        "name",
        "unique",
        "sparse",
        "expireAfterSeconds",
        "partialFilterExpression",
        "collation",
        "hidden",
    }
    assert options["name"] == "seen_unique"
    assert options["unique"] is True
    assert options["sparse"] is True
    assert options["expireAfterSeconds"] == 3600
    assert options["collation"] == {"locale": "en", "strength": 2}
    assert options["hidden"] is True
    seen_gt = options["partialFilterExpression"]["seen"]["$gt"]
    assert isinstance(seen_gt, datetime.datetime)
    assert seen_gt.replace(tzinfo=None) == datetime.datetime(2020, 1, 1)


def test_builder_and_codegen_produce_matching_index_documents():
    from beanie.platform.introspection._index_options import index_spec_options

    specs = (
        IndexSpec(name="_id_", keys=(("_id", 1),)),
        IndexSpec(name="simple_1", keys=(("simple", 1),)),
        IndexSpec(
            name="ttl_zero", keys=(("created", 1),), expire_after_seconds=0
        ),
        IndexSpec(
            name="seen_unique",
            keys=(("seen", 1),),
            unique=True,
            sparse=True,
            expire_after_seconds=3600,
            partial_filter='{"seen":{"$gt":{"$date":"2020-01-01T00:00:00Z"}}}',
            collation='{"locale":"en","strength":2}',
            options='{"hidden":true,"2dsphereIndexVersion":2}',
        ),
    )
    schema = schema_of(collection_of("events", indexes=specs))
    built_cls = _builder.build_documents(schema)["events"]
    generated_cls = _exec_generated_document(_codegen.generate_source(schema))

    built_docs = [idx.document for idx in built_cls.Settings.indexes]
    generated_docs = [idx.document for idx in generated_cls.Settings.indexes]
    assert built_docs == generated_docs
    assert len(built_docs) == 3

    for spec, doc in zip(
        sorted(specs[1:], key=lambda s: s.name), built_docs, strict=True
    ):
        expected = index_spec_options(spec)
        for key, value in expected.items():
            assert doc[key] == value


def _normalize_annotation(annotation: Any) -> Any:
    origin = get_origin(annotation)
    if origin is Annotated:
        return _normalize_annotation(get_args(annotation)[0])
    if origin is not None:
        return (
            origin,
            tuple(_normalize_annotation(a) for a in get_args(annotation)),
        )
    return annotation


def test_scalar_spec_builder_and_codegen_agree_for_every_bson_kind():
    from beanie.platform.introspection._resolve import scalar_spec

    scalars: list[Scalar] = []
    for kind in BSON_KINDS:
        if kind == "binData":
            scalars.extend(
                [
                    Scalar("binData", None),
                    Scalar("binData", 0),
                    Scalar("binData", 4),
                    Scalar("binData", 128),
                ]
            )
        else:
            scalars.append(Scalar(kind))
    scalars.extend([Scalar("null"), Scalar("unknown")])

    for index, scalar in enumerate(scalars):
        spec = scalar_spec(scalar)
        field_name = f"value_{index}"
        schema = schema_of(
            collection_of(
                "items",
                FieldSchema(field_name, (scalar,), required=True),
            )
        )
        built_cls = _builder.build_documents(schema)["items"]
        generated_cls = _exec_generated_document(
            _codegen.generate_source(schema)
        )

        built_field = built_cls.model_fields[field_name]
        generated_field = generated_cls.model_fields[field_name]
        assert _normalize_annotation(
            built_field.annotation
        ) == _normalize_annotation(spec.runtime_type), scalar
        assert _normalize_annotation(
            generated_field.annotation
        ) == _normalize_annotation(spec.runtime_type), scalar
        assert built_field.metadata == generated_field.metadata, scalar
        assert spec.source_members, scalar
