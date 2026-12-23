"""Feature tests for index option inspection/roundtrip and class-family field
hints (sensitive marks and link targets shared across a model hierarchy)."""

import ast
import dataclasses
import json
from typing import Any, Literal

import pytest
from pydantic import BaseModel
from pymongo import IndexModel

from beanie import Document
from beanie._modes import Mode
from beanie._odm.fields.indexed import IndexModelField
from beanie.fields import Link, Sensitive
from beanie.platform.access._audit import MemoryAudit
from beanie.platform.access._policy import Policy
from beanie.platform.access._service import DataService
from beanie.platform.introspection import _builder as builder
from beanie.platform.introspection import _codegen as codegen
from beanie.platform.introspection import _inspector as inspector
from beanie.platform.introspection import _sampler as sampler
from beanie.platform.introspection._diff import diff_schemas
from beanie.platform.introspection._index_options import index_options
from beanie.platform.introspection._ir import (
    CollectionSchema,
    DatabaseSchema,
    FieldSchema,
    IndexSpec,
    ObjectType,
    Scalar,
    ServerInfo,
)
from beanie.platform.introspection._models import _index_spec, from_models
from beanie.platform.introspection._serialize import dumps, loads
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.feature

FULL = sampler.SampleOptions(strategy="full")


def _collection_schema(name, *fields, indexes=()):
    return CollectionSchema(
        name=name,
        kind="collection",
        source="inferred",
        id_type=(Scalar("objectId"),),
        root=ObjectType(fields=tuple(fields)),
        indexes=tuple(indexes),
    )


def _database_schema(*collections):
    return DatabaseSchema(
        database="shop",
        generated_at="2026-10-07T00:00:00Z",
        server=ServerInfo(version="8.0.0", is_atlas=False, topology="replset"),
        collections=tuple(collections),
    )


async def _create_indexed_collection(database, name="articles"):
    collection = database[name]
    await collection.insert_many([{"title": "a", "body": "b"}])
    await collection.create_index(
        [("body", "text"), ("title", "text")],
        name="txt",
        weights={"title": 10},
        default_language="russian",
        language_override="lang",
    )
    await collection.create_index(
        [("$**", 1)], name="wild", wildcardProjection={"meta": 1}
    )
    await collection.create_index([("title", 1)], name="hid", hidden=True)
    await collection.create_index([("where", "2dsphere")], name="geo")
    return collection


async def _read_indexes(database, name):
    schema = await inspector.inspect_collection(database, name, options=FULL)
    return {i.name: i for i in schema.indexes}


# -------------------------------------------------------------- index options


async def test_the_options_of_an_index_are_read():
    async with scratch_database("idx_opt") as database:
        await _create_indexed_collection(database, "src")
        found = await _read_indexes(database, "src")
        txt = json.loads(found["txt"].options)
        assert txt["weights"] == {"body": 1, "title": 10}
        assert txt["default_language"] == "russian"
        assert txt["language_override"] == "lang"
        assert json.loads(found["wild"].options) == {
            "wildcardProjection": {"meta": 1}
        }
        assert json.loads(found["hid"].options) == {"hidden": True}
        assert found["geo"].options is None
        assert found["_id_"].options is None


async def test_the_options_are_written_again_by_the_builder():
    async with scratch_database("idx_opt") as database:
        await _create_indexed_collection(database, "src")
        found = await _read_indexes(database, "src")
        dst = database["dst"]
        await dst.insert_many([{"title": "a", "body": "b"}])
        models = builder._index_models(
            [i for i in found.values() if i.name != "_id_"]
        )
        await dst.create_indexes(models)
        again = await _read_indexes(database, "dst")
        for name in ("txt", "wild", "hid", "geo"):
            assert again[name].options == found[name].options
            assert again[name].keys == found[name].keys


def test_the_generated_code_has_the_options():
    spec = IndexSpec(
        name="wild",
        keys=(("$**", 1),),
        options='{"hidden":true,"wildcardProjection":{"meta":1}}',
    )
    source = codegen.generate_source(
        _database_schema(
            _collection_schema(
                "articles",
                FieldSchema("count", (Scalar("int"),)),
                indexes=(spec,),
            )
        )
    )
    assert "wildcardProjection={'meta': 1}" in source or (
        'wildcardProjection={"meta": 1}' in source
    )
    assert "hidden=True" in source
    ast.parse(source)


def test_a_change_of_the_options_is_a_drift():
    one = IndexSpec(
        name="idx", keys=(("count", 1),), options='{"hidden":true}'
    )
    two = dataclasses.replace(one, options=None)
    field = FieldSchema("count", (Scalar("int"),))
    left = _database_schema(
        _collection_schema("articles", field, indexes=(one,))
    )
    right = _database_schema(
        _collection_schema("articles", field, indexes=(two,))
    )
    report = diff_schemas(left, right)
    assert any("index" in item.kind for item in report.items)


def test_the_options_survive_the_schema_file():
    spec = IndexSpec(
        name="idx", keys=(("count", 1),), options='{"hidden":true}'
    )
    field = FieldSchema("count", (Scalar("int"),))
    schema = _database_schema(
        _collection_schema("articles", field, indexes=(spec,))
    )
    again = loads(dumps(schema))
    assert again.collections[0].indexes[0].options == '{"hidden":true}'


def test_a_declared_text_index_gives_the_same_options_as_the_server():
    declared = _index_spec(
        IndexModelField(
            IndexModel(
                [("body", "text"), ("title", "text")],
                name="txt",
                weights={"title": 10},
            )
        )
    )
    assert json.loads(declared.options) == {
        "weights": {"body": 1, "title": 10}
    }
    plain = _index_spec(
        IndexModelField(IndexModel([("title", "text")], name="t"))
    )
    assert plain.options is None


def test_a_whole_float_and_an_int_give_the_same_options():
    server = {"key": {"loc": "2d"}, "bits": 16, "min": -100.0, "max": 100.0}
    declared = {"key": {"loc": "2d"}, "bits": 16, "min": -100, "max": 100}
    assert index_options(server) == index_options(declared)
    assert json.loads(index_options(server)) == {
        "bits": 16,
        "max": 100,
        "min": -100,
    }


def test_a_fraction_is_kept():
    options = index_options({"key": {"loc": "2d"}, "min": -0.5})
    assert json.loads(options) == {"min": -0.5}


def test_a_version_other_than_the_default_is_an_option():
    old = index_options({"key": {"title": "text"}, "textIndexVersion": 2})
    assert json.loads(old) == {"textIndexVersion": 2}
    assert (
        index_options({"key": {"title": "text"}, "textIndexVersion": 3})
        is None
    )
    geo = index_options(
        {"key": {"loc": "2dsphere"}, "2dsphereIndexVersion": 2}
    )
    assert json.loads(geo) == {"2dsphereIndexVersion": 2}
    assert (
        index_options({"key": {"loc": "2dsphere"}, "2dsphereIndexVersion": 3})
        is None
    )


def test_an_option_that_is_not_a_python_name_is_still_valid_source():
    spec = IndexSpec(
        name="geo",
        keys=(("where", "2dsphere"),),
        options='{"2dsphereIndexVersion":2}',
    )
    source = codegen.generate_source(
        _database_schema(
            _collection_schema(
                "places",
                FieldSchema("count", (Scalar("int"),)),
                indexes=(spec,),
            )
        )
    )
    ast.parse(source)
    assert '"2dsphereIndexVersion": 2' in source


# --------------------------------------------------------------- family hints


class Account(Document):
    name: str
    secret: Any = ""

    class Settings:
        is_root = True


class PlainAccount(Account):
    secret: Literal["a", "b"] = "a"


class MarkedAccount(Account):
    secret: Sensitive[str] = Sensitive[str]("")


class Owner(Document):
    name: str


class Holder(Document):
    name: str
    owner: str = ""

    class Settings:
        is_root = True


class LinkedHolder(Holder):
    owner: Link[Owner] | None = None


def test_one_class_marking_a_field_sensitive_marks_it_for_the_family():
    for order in (
        [Account, PlainAccount, MarkedAccount],
        [Account, MarkedAccount, PlainAccount],
    ):
        root = from_models(order).collection("Account").root
        assert root.field("secret").hints.sensitive is True


def test_a_link_in_one_class_gives_the_family_its_ref_collection():
    for order in ([Holder, LinkedHolder], [LinkedHolder, Holder]):
        root = from_models(order).collection("Holder").root
        assert root.field("owner").hints.ref_collection == "Owner"


def test_the_enum_values_of_a_sensitive_family_field_are_dropped():
    unmarked = from_models([Account, PlainAccount]).collection("Account").root
    assert unmarked.field("secret").hints.enum_values == ("a", "b")
    for order in (
        [Account, PlainAccount, MarkedAccount],
        [Account, MarkedAccount, PlainAccount],
    ):
        root = from_models(order).collection("Account").root
        assert root.field("secret").hints.sensitive is True
        assert root.field("secret").hints.enum_values is None


class BillingPart(BaseModel):
    number: Sensitive[str]
    kind: str


class Customer(Document):
    name: str
    email: Sensitive[str]
    billing: BillingPart
    notes: list[BillingPart] = []


async def test_the_service_shows_the_marked_fields_as_they_are():
    async with scratch_database("sens_srv") as database:
        await init_on(database, Customer)
        await database["Customer"].insert_many(
            [
                {
                    "name": "ann",
                    "email": "ann@x.io",
                    "billing": {"number": "4111", "kind": "visa"},
                    "notes": [],
                }
            ]
        )
        service = DataService(
            database,
            Policy(mode=Mode.READ_ONLY),
            models={"Customer": Customer},
            audit=MemoryAudit(),
        )
        page = await service.find("Customer")
        row = page.documents[0]
        assert row["email"] == "ann@x.io"
        assert row["billing"] == {"number": "4111", "kind": "visa"}
