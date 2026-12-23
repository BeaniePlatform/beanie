"""Feature tests for inspecting a real MongoDB database: sampling, inference,
indexes, validators, collection kinds, document-model inspection with custom
ids and class families, and stored stats strategy validation."""

import dataclasses
import datetime
import json

import pytest
from bson import Decimal128, ObjectId
from pymongo import AsyncMongoClient, monitoring
from pymongo.errors import OperationFailure

from beanie import Document
from beanie._odm.enums import InspectionStatuses
from beanie._rights_patterns import Name, Prefix
from beanie.exceptions import IRError, SampleOptionsError
from beanie.platform.introspection import _inspector as inspector
from beanie.platform.introspection import _sampler as sampler
from beanie.platform.introspection._infer import InferConfig
from beanie.platform.introspection._ir import (
    CollectionSchema,
    DatabaseSchema,
    ObjectType,
    SampleStats,
    Scalar,
    ServerInfo,
)
from beanie.platform.introspection._serialize import dumps, from_dict, to_dict
from tests.support.database import (
    init,
    scratch_database,
    server_dsn,
    unique_database_name,
)
from tests.support.failpoint import failpoint, unique_app_name

pytestmark = pytest.mark.feature

FULL = sampler.SampleOptions(strategy="full")
LISTED = InferConfig(
    sensitive_names=(
        "password",
        "passwd",
        "secret",
        "token",
        "apikey",
        "private",
        "credential",
        "ssn",
        "card",
        "iban",
    )
)


def field_named(schema, name):
    found = schema.root.field(name)
    assert found is not None, f"field {name!r} missing"
    return found


def order_docs(count=20):
    return [
        {
            "_id": ObjectId(),
            "status": "paid" if i % 2 else "new",
            "total": Decimal128(f"{i}.50"),
            "created": datetime.datetime(2026, 1, 1 + i % 28),
            "items": [{"sku": f"s{i}", "qty": i}],
            "note": "x" if i % 4 == 0 else None,
        }
        for i in range(count)
    ]


async def make_collection(database, name, docs=None, **create_options):
    if create_options:
        await database.create_collection(name, **create_options)
    elif not docs:
        await database.create_collection(name)
    collection = database[name]
    if docs:
        await collection.insert_many(docs)
    return collection


# ----------------------------------------------------------- one collection


async def test_inferred_collection():
    async with scratch_database("insp") as database:
        await make_collection(database, "orders", order_docs(20))
        schema = await inspector.inspect_collection(
            database, "orders", options=FULL
        )
        assert schema.name == "orders"
        assert schema.kind == "collection"
        assert schema.source == "inferred"
        assert schema.id_type == (Scalar("objectId"),)
        assert schema.error is None
        assert set(field_named(schema, "status").types) == {Scalar("string")}
        assert field_named(schema, "total").types == (Scalar("decimal"),)
        assert field_named(schema, "created").types == (Scalar("date"),)
        assert field_named(schema, "note").nullable is True
        assert schema.stats is not None
        assert schema.stats.sampled == 20
        assert schema.stats.strategy == "full"
        assert schema.stats.estimated_total == 20


async def test_complete_scan_marks_always_present_fields_required():
    async with scratch_database("insp") as database:
        await make_collection(database, "orders", order_docs(10))
        schema = await inspector.inspect_collection(
            database, "orders", options=FULL
        )
        assert field_named(schema, "status").required is True
        assert field_named(schema, "note").required is False


async def test_partial_scan_never_marks_fields_required():
    async with scratch_database("insp") as database:
        await make_collection(database, "orders", order_docs(50))
        options = sampler.SampleOptions(strategy="sample", size=10)
        schema = await inspector.inspect_collection(
            database, "orders", options=options
        )
        assert schema.stats is not None
        assert schema.stats.sampled == 10
        assert all(not f.required for f in schema.root.fields)
        assert any("sample" in note for note in schema.notes)


async def test_max_documents_bound_is_reported():
    async with scratch_database("insp") as database:
        await make_collection(database, "orders", order_docs(30))
        options = sampler.SampleOptions(strategy="full", max_documents=10)
        schema = await inspector.inspect_collection(
            database, "orders", options=options
        )
        assert schema.stats is not None
        assert schema.stats.sampled == 10
        assert all(not f.required for f in schema.root.fields)
        assert any("max_documents" in note for note in schema.notes)


async def test_empty_and_missing_collections():
    async with scratch_database("insp") as database:
        await make_collection(database, "empty")
        empty = await inspector.inspect_collection(
            database, "empty", options=FULL
        )
        assert empty.root == ObjectType(fields=())
        assert empty.stats is not None
        assert empty.stats.sampled == 0
        assert empty.error is None

        missing = await inspector.inspect_collection(
            database, "never_created", options=FULL
        )
        assert missing.root == ObjectType(fields=())
        assert missing.stats is not None
        assert missing.stats.sampled == 0
        assert missing.indexes == ()
        assert missing.error is None


async def test_indexes_are_read():
    async with scratch_database("insp") as database:
        collection = await make_collection(database, "indexed", order_docs(5))
        await collection.create_index([("status", 1), ("created", -1)])
        await collection.create_index("total", unique=True, sparse=True)
        await collection.create_index(
            "created", name="ttl", expireAfterSeconds=3600
        )
        await collection.create_index(
            "status",
            name="partial",
            partialFilterExpression={"status": "paid"},
        )
        await collection.create_index([("status", "text")], name="txt")

        schema = await inspector.inspect_collection(
            database, "indexed", options=FULL
        )
        by_name = {i.name: i for i in schema.indexes}
        assert by_name["_id_"].keys == (("_id", 1),)
        assert by_name["status_1_created_-1"].keys == (
            ("status", 1),
            ("created", -1),
        )
        assert by_name["total_1"].unique is True
        assert by_name["total_1"].sparse is True
        assert by_name["ttl"].expire_after_seconds == 3600
        assert json.loads(by_name["partial"].partial_filter) == {
            "status": "paid"
        }
        assert by_name["txt"].keys == (("status", "text"),)


# --------------------------------------------------------------- validators

VALIDATOR = {
    "$jsonSchema": {
        "bsonType": "object",
        "required": ["name"],
        "properties": {
            "name": {"bsonType": "string"},
            "age": {"bsonType": "int"},
        },
    }
}


async def test_validator_is_the_schema_source():
    async with scratch_database("insp") as database:
        await make_collection(
            database, "people", [{"name": "a", "age": 1}], validator=VALIDATOR
        )
        schema = await inspector.inspect_collection(database, "people")
        assert schema.source == "validator"
        assert field_named(schema, "name").required is True
        assert field_named(schema, "age").types == (Scalar("int"),)
        assert schema.validator is not None
        assert json.loads(schema.validator) == VALIDATOR
        assert schema.stats is None
        assert any("validator" in note for note in schema.notes)


async def test_validator_can_be_ignored():
    async with scratch_database("insp") as database:
        await make_collection(
            database, "people", [{"name": "a", "age": "not an int"}]
        )
        await database.command(
            "collMod", "people", validator=VALIDATOR, validationLevel="off"
        )

        schema = await inspector.inspect_collection(
            database, "people", options=FULL, use_validator=False
        )
        assert schema.source == "inferred"
        assert field_named(schema, "age").types == (Scalar("string"),)
        assert schema.validator is not None


async def test_non_json_schema_validator_is_recorded_but_not_used():
    async with scratch_database("insp") as database:
        await make_collection(
            database,
            "checked",
            [{"count": 1}],
            validator={"count": {"$exists": True}},
        )
        schema = await inspector.inspect_collection(
            database, "checked", options=FULL
        )
        assert schema.source == "inferred"
        assert schema.validator is not None
        assert field_named(schema, "count").types == (Scalar("int"),)
        assert any("JSON Schema" in note for note in schema.notes)


# ---------------------------------------------------------- collection kinds


async def test_view_kind():
    async with scratch_database("insp") as database:
        await make_collection(database, "base", order_docs(3))
        await make_collection(
            database,
            "base_view",
            viewOn="base",
            pipeline=[{"$match": {"status": "new"}}],
        )
        schema = await inspector.inspect_collection(
            database, "base_view", options=FULL
        )
        assert schema.kind == "view"
        assert schema.view_of == "base"
        assert schema.indexes == ()


async def test_capped_kind():
    async with scratch_database("insp") as database:
        await make_collection(
            database, "log", [{"msg": "x"}], capped=True, size=4096, max=10
        )
        schema = await inspector.inspect_collection(
            database, "log", options=FULL
        )
        assert schema.kind == "capped"
        assert schema.options is not None
        assert json.loads(schema.options)["capped"] is True


async def test_timeseries_kind():
    async with scratch_database("insp") as database:
        await make_collection(
            database,
            "metrics",
            [{"ts": datetime.datetime(2026, 1, 1), "value": 1.5}],
            timeseries={"timeField": "ts"},
        )
        schema = await inspector.inspect_collection(
            database, "metrics", options=FULL
        )
        assert schema.kind == "timeseries"
        assert field_named(schema, "value").types == (Scalar("double"),)


async def test_gridfs_kinds():
    async with scratch_database("insp") as database:
        await make_collection(
            database, "blobs.files", [{"filename": "a", "length": 1}]
        )
        await make_collection(
            database, "blobs.chunks", [{"files_id": 1, "n": 0}]
        )
        files = await inspector.inspect_collection(
            database, "blobs.files", options=FULL
        )
        chunks = await inspector.inspect_collection(
            database, "blobs.chunks", options=FULL
        )
        assert files.kind == "gridfs_files"
        assert chunks.kind == "gridfs_chunks"


# ----------------------------------------------------------------- database


async def test_database_inspection():
    async with scratch_database("insp") as database:
        await make_collection(database, "orders", order_docs(5))
        await make_collection(database, "customers", [{"name": "a"}])
        schema = await inspector.inspect_database(
            database, options=FULL, generated_at="2026-10-07T00:00:00Z"
        )
        assert schema.database == database.name
        assert schema.generated_at == "2026-10-07T00:00:00Z"
        assert [c.name for c in schema.collections] == ["customers", "orders"]
        assert schema.server.version[0].isdigit()
        assert schema.server.is_atlas is False
        assert schema.server.topology in {"standalone", "replset", "sharded"}


async def test_system_collections_are_never_inspected():
    async with scratch_database("insp") as database:
        await make_collection(database, "orders", order_docs(2))
        await make_collection(
            database, "orders_view", viewOn="orders", pipeline=[]
        )
        names = [
            c.name
            for c in (
                await inspector.inspect_database(database, options=FULL)
            ).collections
        ]
        assert "orders_view" in names
        assert not any(name.startswith("system.") for name in names)


async def test_only_and_exclude_accept_globs():
    async with scratch_database("insp") as database:
        for name in ("orders", "order_items", "customers", "audit_log"):
            await make_collection(database, name, [{"count": 1}])
        schema = await inspector.inspect_database(
            database,
            only=[Prefix("order"), Name("audit_log")],
            exclude=[Name("order_items")],
            options=FULL,
        )
        assert [c.name for c in schema.collections] == ["audit_log", "orders"]


async def test_inspection_is_deterministic():
    async with scratch_database("insp") as database:
        await make_collection(database, "orders", order_docs(10))
        await make_collection(
            database, "customers", [{"name": "a"}, {"name": "b"}]
        )
        first = await inspector.inspect_database(
            database, options=FULL, generated_at="x"
        )
        second = await inspector.inspect_database(
            database, options=FULL, generated_at="x"
        )
        assert dumps(first) == dumps(second)
        assert dataclasses.replace(first, generated_at="y") != first


async def test_no_secret_values_reach_the_schema():
    secret = "hunter2-very-secret"
    async with scratch_database("insp") as database:
        await make_collection(
            database,
            "users",
            [
                {"name": "a", "password": secret, "cards": [{"token": secret}]}
                for _ in range(60)
            ],
        )
        schema = await inspector.inspect_database(
            database, options=FULL, config=LISTED
        )
        assert secret not in dumps(schema)


async def test_connection_string_never_appears():
    async with scratch_database("insp") as database:
        await make_collection(database, "orders", order_docs(2))
        schema = await inspector.inspect_database(database, options=FULL)
        dumped = dumps(schema)
        assert server_dsn() not in dumped
        assert "://" not in dumped


# ------------------------------------------------- failures and concurrency


async def test_one_failing_collection_does_not_abort_the_rest():
    app_name = unique_app_name()
    db_name = unique_database_name("insp_fail")
    async with AsyncMongoClient(server_dsn(), appName=app_name) as client:
        database = client[db_name]
        try:
            await make_collection(database, "alpha", [{"count": 1}])
            await make_collection(database, "beta", [{"count": 1}])
            async with failpoint(
                client,
                mode={"times": 1},
                data={
                    "failCommands": ["listIndexes"],
                    "errorCode": 8000,
                },
            ):
                schema = await inspector.inspect_database(
                    database, options=FULL, concurrency=1
                )
            failed = [c for c in schema.collections if c.error is not None]
            succeeded = [c for c in schema.collections if c.error is None]
            assert len(failed) == 1
            assert len(succeeded) == 1
            assert failed[0].error is not None
            assert "OperationFailure" in failed[0].error
            assert "failCommand" in failed[0].error
        finally:
            await client.drop_database(db_name)


class ConcurrencyListener(monitoring.CommandListener):
    def __init__(self) -> None:
        self.in_flight = 0
        self.peak = 0
        self.find_count = 0

    def started(self, event: monitoring.CommandStartedEvent) -> None:
        if event.command_name == "find":
            self.find_count += 1
            self.in_flight += 1
            self.peak = max(self.peak, self.in_flight)

    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        if event.command_name == "find":
            self.in_flight -= 1

    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        if event.command_name == "find":
            self.in_flight -= 1


async def test_concurrency_is_bounded():
    listener = ConcurrencyListener()
    async with scratch_database("insp_conc", listeners=[listener]) as database:
        for index in range(8):
            await make_collection(
                database, f"bucket_{index}", [{"value": index}]
            )
        schema = await inspector.inspect_database(
            database, options=FULL, concurrency=2
        )
        assert len(schema.collections) == 8
        assert listener.find_count == 8
        assert 1 <= listener.peak <= 2


# --------------------------------------------------------------- heuristics


async def test_hints_and_discriminator_reach_the_schema():
    docs = []
    for i in range(80):
        if i % 2:
            docs.append(
                {"kind": "card", "last4": "1234", "email": f"u{i}@example.com"}
            )
        else:
            docs.append(
                {"kind": "bank", "iban": "DE00", "email": f"u{i}@example.com"}
            )
    async with scratch_database("insp") as database:
        await make_collection(database, "payments", docs)
        schema = await inspector.inspect_collection(
            database, "payments", options=FULL
        )
        assert field_named(schema, "kind").hints.enum_values == (
            "bank",
            "card",
        )
        assert field_named(schema, "email").hints.format == "email"
        assert schema.discriminator is not None
        assert schema.discriminator.field == "kind"
        assert schema.discriminator.values == ("bank", "card")


async def test_sensitive_fields_are_flagged_and_keep_no_values():
    secret = "swordfish-123"
    async with scratch_database("insp") as database:
        await make_collection(
            database,
            "accounts",
            [{"name": "a", "password": secret} for _ in range(80)],
        )
        schema = await inspector.inspect_collection(
            database, "accounts", options=FULL, config=LISTED
        )
        password = field_named(schema, "password")
        assert password.hints.sensitive is True
        assert password.hints.enum_values is None
        whole = await inspector.inspect_database(
            database, options=FULL, config=LISTED
        )
        assert secret not in dumps(whole)


# --------------------------------------------- Document.inspect_collection IDs


class StringKeyRecord(Document):
    id: str
    quantity: int


class IntegerKeyRecord(Document):
    id: int
    quantity: int


async def test_str_id_with_one_bad_row():
    async with init(StringKeyRecord):
        await StringKeyRecord(id="good", quantity=1).insert()
        bad_id = "bad"
        await StringKeyRecord.get_pymongo_collection().insert_one(
            {"_id": bad_id, "quantity": "not-an-int"}
        )
        result = await StringKeyRecord.beanie_model.inspect_collection()
        assert result.status == InspectionStatuses.FAIL
        assert [e.document_id for e in result.errors] == [bad_id]
        assert "quantity" in result.errors[0].error


async def test_int_id_with_two_bad_rows():
    async with init(IntegerKeyRecord):
        await IntegerKeyRecord.get_pymongo_collection().insert_many(
            [
                {"_id": 1, "quantity": "bad"},
                {"_id": 2, "quantity": 5},
                {"_id": 3, "quantity": "worse"},
            ]
        )
        result = await IntegerKeyRecord.beanie_model.inspect_collection()
        assert result.status == InspectionStatuses.FAIL
        assert [e.document_id for e in result.errors] == [1, 3]


async def test_all_good_rows_is_ok():
    async with init(IntegerKeyRecord):
        await IntegerKeyRecord.get_pymongo_collection().insert_one(
            {"_id": 1, "quantity": 5}
        )
        result = await IntegerKeyRecord.beanie_model.inspect_collection()
        assert result.status == InspectionStatuses.OK
        assert result.errors == []


# ------------------------------------------ Document.inspect_collection family


class Vehicle(Document):
    label: str = ""

    class Settings:
        is_root = True


class Car(Vehicle):
    doors: int


class Sedan(Car):
    trunk_liters: int = 0


class Bike(Vehicle):
    gears: int


def _family_row(model, **fields):
    key = Vehicle.beanie_model.settings.class_key
    return {
        "_id": ObjectId(),
        key: model.beanie_family.class_id,
        "label": "demo",
        **fields,
    }


async def test_a_child_with_valid_rows_is_ok_next_to_a_neighbour():
    async with init(Vehicle, Car, Sedan, Bike):
        collection = Vehicle.get_pymongo_collection()
        await collection.insert_many(
            [_family_row(Car, doors=4), _family_row(Bike, gears=21)]
        )
        for model in (Vehicle, Car, Bike, Sedan):
            result = await model.beanie_model.inspect_collection()
            assert result.status == InspectionStatuses.OK, model
            assert result.errors == []


async def test_a_child_lists_only_the_bad_rows_of_its_own_class():
    async with init(Vehicle, Car, Sedan, Bike):
        collection = Vehicle.get_pymongo_collection()
        bad_car = _family_row(Car)
        await collection.insert_many(
            [bad_car, _family_row(Car, doors=2), _family_row(Bike)]
        )
        car = await Car.beanie_model.inspect_collection()
        assert car.status == InspectionStatuses.FAIL
        assert [e.document_id for e in car.errors] == [bad_car["_id"]]
        bike = await Bike.beanie_model.inspect_collection()
        assert bike.status == InspectionStatuses.FAIL
        assert len(bike.errors) == 1
        assert bike.errors[0].document_id != bad_car["_id"]


async def test_the_root_reads_every_row_and_checks_it_as_the_root():
    async with init(Vehicle, Car, Sedan, Bike):
        collection = Vehicle.get_pymongo_collection()
        await collection.insert_many([_family_row(Car), _family_row(Bike)])
        result = await Vehicle.beanie_model.inspect_collection()
        assert result.status == InspectionStatuses.OK


async def test_a_child_reads_the_rows_of_its_own_children():
    async with init(Vehicle, Car, Sedan, Bike):
        collection = Vehicle.get_pymongo_collection()
        bad_sedan = _family_row(Sedan)
        await collection.insert_many([bad_sedan, _family_row(Sedan, doors=4)])
        car = await Car.beanie_model.inspect_collection()
        assert [e.document_id for e in car.errors] == [bad_sedan["_id"]]
        sedan = await Sedan.beanie_model.inspect_collection()
        assert [e.document_id for e in sedan.errors] == [bad_sedan["_id"]]


async def test_a_row_of_an_unknown_class_belongs_to_no_child():
    async with init(Vehicle, Car, Sedan, Bike):
        collection = Vehicle.get_pymongo_collection()
        stray = {
            "_id": ObjectId(),
            Vehicle.beanie_model.settings.class_key: "Vehicle.Ghost",
            "label": "stray",
        }
        await collection.insert_many([stray, _family_row(Car, doors=4)])
        for model in (Car, Bike):
            result = await model.beanie_model.inspect_collection()
            assert all(e.document_id != stray["_id"] for e in result.errors)


async def test_the_limit_counts_the_rows_of_the_class():
    async with init(Vehicle, Car, Sedan, Bike):
        collection = Vehicle.get_pymongo_collection()
        bad_car = _family_row(Car)
        await collection.insert_many(
            [_family_row(Bike), _family_row(Bike), bad_car]
        )
        result = await Car.beanie_model.inspect_collection(limit=1)
        assert result.status == InspectionStatuses.FAIL
        assert [e.document_id for e in result.errors] == [bad_car["_id"]]


# ---------------------------- server faults, permissions, and collection info


async def test_a_collection_that_is_gone_has_no_indexes():
    async with scratch_database("insp_idx") as database:
        notes: list[str] = []
        indexes = await inspector._read_indexes(
            database["never_created"], notes
        )
        assert indexes == ()
        assert notes == []


async def test_a_user_who_may_not_list_indexes_gets_a_note():
    app_name = unique_app_name()
    db_name = unique_database_name("insp_unauth_idx")
    async with AsyncMongoClient(server_dsn(), appName=app_name) as client:
        database = client[db_name]
        try:
            collection = await make_collection(
                database, "orders", [{"count": 1}]
            )
            notes: list[str] = []
            async with failpoint(
                client,
                mode={"times": 1},
                data={"failCommands": ["listIndexes"], "errorCode": 13},
            ):
                indexes = await inspector._read_indexes(collection, notes)
            assert indexes == ()
            assert notes == [
                "the database user may not list indexes, so the indexes of "
                "this collection are not known"
            ]
        finally:
            await client.drop_database(db_name)


async def test_another_error_while_listing_indexes_is_raised():
    app_name = unique_app_name()
    db_name = unique_database_name("insp_err_idx")
    async with AsyncMongoClient(server_dsn(), appName=app_name) as client:
        database = client[db_name]
        try:
            collection = await make_collection(
                database, "orders", [{"count": 1}]
            )
            async with failpoint(
                client,
                mode={"times": 1},
                data={"failCommands": ["listIndexes"], "errorCode": 8000},
            ):
                with pytest.raises(OperationFailure) as caught:
                    await inspector._read_indexes(collection, [])
            assert caught.value.code == 8000
            assert "failCommand" in str(caught.value)
        finally:
            await client.drop_database(db_name)


async def test_a_server_without_search_has_no_search_indexes():
    async with scratch_database("insp_srch") as database:
        collection = await make_collection(database, "orders", [{"count": 1}])
        assert await inspector._read_search_indexes(collection) == ()


async def test_collection_info_reads_existing_and_missing_collections():
    async with scratch_database("insp_info") as database:
        await make_collection(database, "orders", [{"count": 1}])
        info = await inspector._collection_info(database, "orders")
        assert info is not None
        assert info["name"] == "orders"
        assert info["type"] == "collection"
        assert await inspector._collection_info(database, "missing") is None


class ListCollectionsListener(monitoring.CommandListener):
    def __init__(self) -> None:
        self.commands: list[dict] = []

    def started(self, event: monitoring.CommandStartedEvent) -> None:
        if event.command_name == "listCollections":
            self.commands.append(dict(event.command))

    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        return None

    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        return None


async def test_a_user_without_the_list_privilege_falls_back_to_names_only():
    app_name = unique_app_name()
    db_name = unique_database_name("insp_unauth_col")
    listener = ListCollectionsListener()
    async with AsyncMongoClient(
        server_dsn(), appName=app_name, event_listeners=[listener]
    ) as client:
        database = client[db_name]
        try:
            await make_collection(database, "orders", [{"count": 1}])
            listener.commands.clear()
            async with failpoint(
                client,
                mode={"times": 1},
                data={"failCommands": ["listCollections"], "errorCode": 13},
            ):
                info = await inspector._collection_info(database, "orders")
            assert info is not None
            assert info["name"] == "orders"
            assert len(listener.commands) == 2
            assert listener.commands[-1].get("nameOnly") is True
            assert listener.commands[-1].get("authorizedCollections") is True
        finally:
            await client.drop_database(db_name)


async def test_another_error_of_listing_collections_is_raised():
    app_name = unique_app_name()
    db_name = unique_database_name("insp_err_col")
    async with AsyncMongoClient(server_dsn(), appName=app_name) as client:
        database = client[db_name]
        try:
            await make_collection(database, "orders", [{"count": 1}])
            async with failpoint(
                client,
                mode={"times": 1},
                data={"failCommands": ["listCollections"], "errorCode": 8000},
            ):
                with pytest.raises(OperationFailure) as caught:
                    await inspector._collection_info(database, "orders")
            assert caught.value.code == 8000
            assert "failCommand" in str(caught.value)
        finally:
            await client.drop_database(db_name)


async def test_gridfs_kind_requires_both_files_and_chunks():
    async with scratch_database("insp_gfs") as database:
        await make_collection(database, "fs.files", [{"filename": "a"}])
        assert await inspector._gridfs_kind(database, "fs.files") is None
        assert await inspector._gridfs_kind(database, "orders") is None
        assert await inspector._gridfs_kind(database, ".files") is None

        await make_collection(database, "fs.chunks", [{"n": 0}])
        assert (
            await inspector._gridfs_kind(database, "fs.files")
            == "gridfs_files"
        )
        assert (
            await inspector._gridfs_kind(database, "fs.chunks")
            == "gridfs_chunks"
        )


async def test_server_info_falls_back_when_build_info_and_hello_fail():
    app_name = unique_app_name()
    db_name = unique_database_name("insp_srv")
    async with AsyncMongoClient(server_dsn(), appName=app_name) as client:
        database = client[db_name]
        try:
            async with failpoint(
                client,
                mode="alwaysOn",
                data={
                    "failCommands": ["buildInfo", "hello"],
                    "errorCode": 13,
                },
            ):
                info = await inspector._server_info(database)
            assert (info.version, info.topology, info.is_atlas) == (
                "unknown",
                "standalone",
                False,
            )
        finally:
            await client.drop_database(db_name)


async def test_a_concurrency_below_one_is_refused():
    async with scratch_database("insp_conc0") as database:
        with pytest.raises(SampleOptionsError) as caught:
            await inspector.inspect_database(database, concurrency=0)
        assert "concurrency must be at least 1, got 0" in str(caught.value)
        assert "concurrency=4" in caught.value.beanie_hint


# -------------------------------------------- stored stats strategy validation


def _serialized_schema_with_strategy(strategy: str) -> dict:
    schema = DatabaseSchema(
        database="shop",
        generated_at="2026-10-07T00:00:00Z",
        server=ServerInfo(version="8.0.0", is_atlas=False, topology="replset"),
        collections=(
            CollectionSchema(
                name="orders",
                kind="collection",
                source="inferred",
                id_type=(Scalar("objectId"),),
                root=ObjectType(fields=()),
                stats=SampleStats(
                    sampled=5, estimated_total=5, strategy="full"
                ),
            ),
        ),
    )
    payload = to_dict(schema)
    payload["collections"][0]["stats"]["strategy"] = strategy
    return payload


def test_a_strategy_that_is_not_known_is_refused_with_its_place():
    with pytest.raises(IRError) as caught:
        from_dict(_serialized_schema_with_strategy("sometimes"))
    text = str(caught.value)
    assert "stats" in text
    assert "'sometimes'" in text
    assert "sample" in text
    assert "beanie inspect --out schema.json" in caught.value.beanie_hint


@pytest.mark.parametrize("strategy", ["sample", "head", "recent", "full"])
def test_every_known_strategy_is_read(strategy):
    schema = from_dict(_serialized_schema_with_strategy(strategy))
    assert schema.collections[0].stats is not None
    assert schema.collections[0].stats.strategy == strategy


async def test_sensitive_literals_are_masked_in_validator_partial_index_and_view():
    async with scratch_database("insp_mask") as database:
        await database.create_collection(
            "credentials",
            validator={
                "$jsonSchema": {
                    "bsonType": "object",
                    "properties": {
                        "api_key": {
                            "bsonType": "string",
                            "enum": ["secret-key-alpha", "secret-key-beta"],
                            "pattern": "^secret-key-",
                        },
                        "secrets": {
                            "bsonType": "object",
                            "properties": {
                                "pin": {
                                    "bsonType": "string",
                                    "enum": ["nested-pin-111"],
                                }
                            },
                        },
                        "status": {
                            "bsonType": "string",
                            "enum": ["open", "closed"],
                        },
                    },
                }
            },
        )
        collection = database["credentials"]
        await collection.create_index(
            [("status", 1)],
            name="active_secret_idx",
            partialFilterExpression={
                "$and": [
                    {"api_key": {"$eq": "idx-secret-999"}},
                    {"auth.secret_token": "dotted-secret-555"},
                    {"status": "open"},
                ]
            },
        )
        await database.command(
            {
                "create": "active_credentials",
                "viewOn": "credentials",
                "pipeline": [
                    {
                        "$match": {
                            "$and": [
                                {"secret_token": {"$eq": "view-secret-888"}},
                                {"auth.password": "nested-view-secret-777"},
                                {"status": "open"},
                            ]
                        }
                    }
                ],
            }
        )

        col_schema = await inspector.inspect_collection(
            database, "credentials", config=LISTED
        )
        assert col_schema.validator is not None
        assert "secret-key-alpha" not in col_schema.validator
        assert "secret-key-beta" not in col_schema.validator
        assert "^secret-key-" not in col_schema.validator
        assert "nested-pin-111" not in col_schema.validator
        assert "secret-key-alpha" not in repr(col_schema.root)
        assert "secret-key-beta" not in repr(col_schema.root)
        assert "nested-pin-111" not in repr(col_schema.root)
        validator_doc = json.loads(col_schema.validator)
        props = validator_doc["$jsonSchema"]["properties"]
        assert "api_key" in props
        assert "secrets" in props
        assert props["status"]["enum"] == ["open", "closed"]

        partial_idx = next(
            idx
            for idx in col_schema.indexes
            if idx.name == "active_secret_idx"
        )
        assert partial_idx.partial_filter is not None
        assert "idx-secret-999" not in partial_idx.partial_filter
        assert "dotted-secret-555" not in partial_idx.partial_filter
        partial_doc = json.loads(partial_idx.partial_filter)
        assert "$and" in partial_doc
        assert "api_key" in partial_doc["$and"][0]
        assert "auth.secret_token" in partial_doc["$and"][1]
        assert partial_doc["$and"][2] == {"status": "open"}

        view_schema = await inspector.inspect_collection(
            database, "active_credentials", config=LISTED
        )
        assert view_schema.options is not None
        assert "view-secret-888" not in view_schema.options
        assert "nested-view-secret-777" not in view_schema.options
        options_doc = json.loads(view_schema.options)
        match_stage = options_doc["pipeline"][0]["$match"]
        assert "$and" in match_stage
        assert "secret_token" in match_stage["$and"][0]
        assert "auth.password" in match_stage["$and"][1]
        assert match_stage["$and"][2] == {"status": "open"}


async def test_list_collections_unauthorized_adds_options_unknown_note():
    app_name = unique_app_name()
    db_name = unique_database_name("insp_unauth_note")
    async with AsyncMongoClient(server_dsn(), appName=app_name) as client:
        database = client[db_name]
        try:
            await make_collection(database, "orders", [{"count": 1}])
            async with failpoint(
                client,
                mode={"times": 1},
                data={"failCommands": ["listCollections"], "errorCode": 13},
            ):
                schema = await inspector.inspect_collection(
                    database, "orders", options=FULL
                )
            assert any(
                "options" in note.lower() and "validator" in note.lower()
                for note in schema.notes
            )
        finally:
            await client.drop_database(db_name)
