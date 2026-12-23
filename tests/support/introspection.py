"""Shared IR schema builders and environment helpers for introspection tests
(dataclasses and helpers only, no Document or BaseModel definitions)."""

import os
from pathlib import Path

from beanie.platform.introspection._ir import (
    AnyType,
    ArrayType,
    CollectionSchema,
    Constraints,
    DatabaseSchema,
    DiscriminatorHint,
    DynamicKeys,
    EnumType,
    FieldSchema,
    Hints,
    IndexSpec,
    ObjectType,
    SampleStats,
    Scalar,
    SearchIndexSpec,
    ServerInfo,
    TypeRef,
    parse_kind,
    parse_source,
)

OBJECT_ID_TYPE: tuple[TypeRef, ...] = (Scalar("objectId"),)


def rich_schema() -> DatabaseSchema:
    """A schema touching every IR construct, used by round-trip, builder, and
    codegen tests."""
    item = ObjectType(
        fields=(
            FieldSchema("sku", (Scalar("string"),), required=True),
            FieldSchema(
                "qty",
                (Scalar("int"), Scalar("long")),
                constraints=Constraints(minimum=0, maximum=1000),
            ),
            FieldSchema(
                "price", (Scalar("decimal"),), presence=0.5, nullable=True
            ),
        )
    )
    orders = CollectionSchema(
        name="orders",
        kind="collection",
        source="inferred",
        id_type=(Scalar("objectId"),),
        root=ObjectType(
            fields=(
                FieldSchema(
                    "status",
                    (EnumType(("new", "paid", "shipped")),),
                    required=True,
                    hints=Hints(enum_values=("new", "paid", "shipped")),
                ),
                FieldSchema("items", (ArrayType((item,)),), required=True),
                FieldSchema(
                    "customer_id",
                    (Scalar("objectId"),),
                    presence=0.97,
                    hints=Hints(ref_collection="customers"),
                ),
                FieldSchema(
                    "email",
                    (Scalar("string"),),
                    presence=0.9,
                    hints=Hints(format="email", sensitive=True),
                ),
                FieldSchema(
                    "uuid",
                    (Scalar("binData", subtype=4),),
                    source="validator",
                    constraints=Constraints(
                        pattern="^x",
                        min_length=1,
                        max_length=40,
                        enum=("a", 1, None),
                        raw='{"a":1}',
                    ),
                ),
                FieldSchema(
                    "tags_by_user",
                    (
                        ObjectType(
                            fields=(),
                            dynamic_keys=DynamicKeys(
                                key_pattern="^[0-9a-f]{24}$",
                                value_types=(Scalar("string"), AnyType()),
                            ),
                        ),
                    ),
                    presence=0.2,
                ),
            )
        ),
        indexes=(
            IndexSpec(name="_id_", keys=(("_id", 1),)),
            IndexSpec(
                name="status_1_created_-1",
                keys=(("status", 1), ("created", -1)),
                unique=False,
                sparse=True,
                expire_after_seconds=3600,
                partial_filter='{"status":{"$exists":true}}',
                collation='{"locale":"en"}',
            ),
            IndexSpec(name="body_text", keys=(("body", "text"),)),
        ),
        search_indexes=(
            SearchIndexSpec(
                name="vec", type="vectorSearch", definition='{"fields":[]}'
            ),
        ),
        validator='{"$jsonSchema":{"bsonType":"object"}}',
        options='{"capped":false}',
        stats=SampleStats(
            sampled=1000, estimated_total=120000, strategy="sample", seed=7
        ),
        discriminator=DiscriminatorHint(field="kind", values=("a", "b")),
        view_of=None,
        notes=("2 documents had total as double",),
        error=None,
    )
    customers = CollectionSchema(
        name="customers",
        kind="view",
        source="model",
        id_type=(Scalar("string"),),
        root=ObjectType(fields=()),
        view_of="orders",
        error="boom",
    )
    return DatabaseSchema(
        database="shop",
        generated_at="2026-10-07T12:00:00Z",
        server=ServerInfo(version="8.0.1", is_atlas=False, topology="replset"),
        collections=(orders, customers),
    )


def collection_of(
    name: str,
    *fields: FieldSchema,
    id_type: tuple[TypeRef, ...] = OBJECT_ID_TYPE,
    indexes: tuple[IndexSpec, ...] = (),
    kind: str = "collection",
    source: str = "inferred",
) -> CollectionSchema:
    """A minimal collection schema made of the given fields."""
    return CollectionSchema(
        name=name,
        kind=parse_kind(kind),
        source=parse_source(source),
        id_type=id_type,
        root=ObjectType(fields=tuple(fields)),
        indexes=indexes,
    )


def schema_of(*collections: CollectionSchema) -> DatabaseSchema:
    """A minimal database schema containing the given collections."""
    return DatabaseSchema(
        database="shop",
        generated_at="2026-10-07T12:00:00Z",
        server=ServerInfo(
            version="8.0.1", is_atlas=False, topology="standalone"
        ),
        collections=tuple(collections),
    )


def pythonpath_env(path: Path) -> dict[str, str]:
    """Copy of `os.environ` with `path` prepended to `PYTHONPATH`."""
    env = dict(os.environ)
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = (
        f"{path}{os.pathsep}{existing}" if existing else str(path)
    )
    return env
