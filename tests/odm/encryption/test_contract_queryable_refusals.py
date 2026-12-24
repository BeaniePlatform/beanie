"""Contract refusal matrix for Queryable Encryption (`MongoQueryable`)."""

from datetime import datetime
from typing import Annotated, Any

import pytest
from bson import Int64
from pymongo import AsyncMongoClient
from pymongo.encryption_options import AutoEncryptionOpts

from beanie import Document
from beanie._encryption import _driver, _prepare, _queryable, _rows
from beanie._encryption._driver import local_key
from beanie._odm.queries.update import UpdateResponse
from beanie.bulk import BulkWriter
from beanie.exceptions import (
    InitError,
    ModelError,
    QueryError,
    StateError,
    UpdateError,
    UsageError,
)
from beanie.fields import (
    Encrypted,
    Keys,
    MongoQueryable,
    QueryRange,
    Search,
    client_encryption_options,
)
from beanie.operators import Eq, In, Set
from tests.support.database import (
    init_on,
    require_replica_set,
    require_server_version,
    scratch_database,
    server_dsn,
    unique_database_name,
)
from tests.support.failpoint import failpoint, unique_app_name

pytestmark = [pytest.mark.contract, pytest.mark.crypto]

ROOT = b"E4-ROOT-0123456789abcdefghijklmnop"
OTHER_ROOT = b"OTHER-ROOT-0123456789abcdefghijklmn"
KEYS = Keys(root=ROOT)
OTHER_KEYS = Keys(root=OTHER_ROOT)


class Patient(Document):
    name: str
    ssn: Annotated[str, Encrypted(MongoQueryable(Search.EQUALITY))]
    age: Annotated[int, Encrypted(MongoQueryable(QueryRange(0, 150)))]
    seen: (
        Annotated[
            datetime,
            Encrypted(
                MongoQueryable(
                    QueryRange(datetime(2000, 1, 1), datetime(2100, 1, 1))
                )
            ),
        ]
        | None
    ) = None


def qe_client(
    database_name: str, app_name: str | None = None, **overrides: Any
) -> AsyncMongoClient:
    settings: dict[str, Any] = {
        "kms_providers": {"local": {"key": local_key(KEYS)}},
        "key_vault_namespace": f"{database_name}.__keyVault",
        "bypass_query_analysis": True,
    }
    settings.update(overrides)
    kwargs: dict[str, Any] = {
        "auto_encryption_opts": AutoEncryptionOpts(**settings)
    }
    if app_name is not None:
        kwargs["appName"] = app_name
    return AsyncMongoClient(server_dsn(), **kwargs)


@pytest.fixture
async def qe():
    async with AsyncMongoClient(server_dsn()) as probe:
        await require_replica_set(probe)
        await require_server_version(probe, (7, 0))
    name = unique_database_name("qe_ref")
    async with qe_client(name) as client:
        try:
            yield client[name]
        finally:
            await client.drop_database(name)


@pytest.fixture
async def ready(qe):
    await require_server_version(qe.client, (8, 0))
    await init_on(qe, Patient, keys=KEYS)
    for name, ssn, age in (
        ("ann", "111", 17),
        ("bob", "222", 40),
        ("cy", "333", 70),
    ):
        await Patient(name=name, ssn=ssn, age=age).insert()
    return qe


@pytest.mark.parametrize(
    "bad",
    ["equality", Search, 5, None, QueryRange],
)
def test_mongo_queryable_refuses_non_search_or_range_argument(bad):
    with pytest.raises(UsageError) as caught:
        MongoQueryable(bad)
    assert "Search.EQUALITY" in (caught.value.beanie_hint or "")


@pytest.mark.parametrize(
    "low, high, msg_part, hint_part",
    [
        (5, 1, "below its high bound", "low < high"),
        (1, 1, "below its high bound", "low < high"),
        ("a", "b", "two ints or two datetimes", "QueryRange(0, 150)"),
        (1, 2.5, "two ints or two datetimes", "QueryRange(0, 150)"),
        (None, 3, "two ints or two datetimes", "QueryRange(0, 150)"),
        (0.0, 1.0, "two ints or two datetimes", "QueryRange(0, 150)"),
    ],
)
def test_query_range_refuses_invalid_bounds_and_types(
    low, high, msg_part, hint_part
):
    with pytest.raises(UsageError) as caught:
        QueryRange(low, high)
    assert msg_part in str(caught.value)
    assert hint_part in (caught.value.beanie_hint or "")


def test_query_range_refuses_bounds_over_64_bits():
    with pytest.raises(UsageError) as caught:
        QueryRange(0, 2**63)
    assert "64-bit ints" in str(caught.value)
    assert "-2**63" in (caught.value.beanie_hint or "")


def test_client_encryption_options_refuses_invalid_keys_or_empty_database_name():
    with pytest.raises(UsageError) as empty_err:
        client_encryption_options(KEYS, "")
    assert "not empty" in str(empty_err.value)
    assert 'client_encryption_options(keys, "shop")' in (
        empty_err.value.beanie_hint or ""
    )
    with pytest.raises(UsageError) as bad_keys_err:
        client_encryption_options(None, "shop")
    assert "Keys(root=...)" in str(bad_keys_err.value)
    assert "init_beanie" in (bad_keys_err.value.beanie_hint or "")


def test_one_field_cannot_declare_two_query_kinds():
    class DualQueryModel(Document):
        value: Annotated[
            int,
            Encrypted(MongoQueryable(Search.EQUALITY)),
            Encrypted(MongoQueryable(QueryRange(0, 5))),
        ]

    with pytest.raises(ModelError) as caught:
        _prepare.check_models([DualQueryModel], KEYS)
    assert "DualQueryModel" in str(caught.value)
    assert "one kind of search" in (caught.value.beanie_hint or "")


@pytest.mark.parametrize(
    "annotation",
    [
        Annotated[str, Encrypted(MongoQueryable(QueryRange(0, 5)))],
        Annotated[float, Encrypted(MongoQueryable(Search.EQUALITY))],
        Annotated[float, Encrypted(MongoQueryable(QueryRange(0, 5)))],
        Annotated[list[str], Encrypted(MongoQueryable(Search.EQUALITY))],
    ],
)
def test_unsupported_field_type_for_query_kind_is_model_error(annotation):
    class UnsupportedFieldModel(Document):
        value: annotation

    with pytest.raises(ModelError) as caught:
        _prepare.check_models([UnsupportedFieldModel], KEYS)
    assert "UnsupportedFieldModel.value" in str(caught.value)
    assert "cannot be used on this type" in str(caught.value)
    assert "QueryRange" in (caught.value.beanie_hint or "")


async def test_plain_client_without_auto_encryption_opts_is_refused():
    async with scratch_database("qe_plain_client") as database:
        with pytest.raises(InitError) as caught:
            await init_on(database, Patient, keys=KEYS)
        assert "Patient.ssn" in str(caught.value)
        assert "MongoQueryable" in str(caught.value)
        hint = caught.value.beanie_hint or ""
        assert "auto_encryption_opts" in hint
        assert "client_encryption_options" in hint
        assert database.name in hint
        assert "MongoAutomatic" not in hint


def test_queryable_field_without_loaded_key_vault_names_mongo_queryable():
    _rows.register(Patient, KEYS, None)
    try:
        place = next(
            p for p in _rows.plan_of(Patient).places if p.field == "ssn"
        )
        with pytest.raises(StateError) as caught:
            _rows.seal_value(Patient, place, "111")
        assert "Patient.ssn is a MongoQueryable field" in str(caught.value)
        assert "MongoExplicit" not in str(caught.value)
        assert "init_beanie" in (caught.value.beanie_hint or "")
    finally:
        _rows.forget(Patient)


def test_typed_does_not_coerce_bool_to_int64():
    assert _queryable.typed(True, "long") is True
    assert _queryable.typed(False, "long") is False
    assert type(_queryable.typed(7, "long")) is Int64
    assert _queryable.typed(7, "long") == 7


async def test_key_vault_failure_mentions_client_options_in_hint():
    app_name = unique_app_name()
    name = unique_database_name("qe_vault_fail")
    async with AsyncMongoClient(server_dsn(), appName=app_name) as client:
        try:
            async with failpoint(
                client,
                data={"failCommands": ["createIndexes"], "errorCode": 13},
            ):
                with pytest.raises(InitError) as caught:
                    await _driver.start(
                        KEYS, client[name]["__keyVault"], ["Patient.ssn"]
                    )
            hint = caught.value.beanie_hint or ""
            assert "bypass_query_analysis" in hint
            assert "auto_encryption_opts" in hint
        finally:
            await client.drop_database(name)


@pytest.mark.queryable_encryption
@pytest.mark.replica_set
async def test_plain_collection_is_refused_with_copy_hint(qe):
    await qe["Patient"].insert_one({"name": "old"})
    with pytest.raises(InitError) as caught:
        await init_on(qe, Patient, keys=KEYS)
    assert "Patient" in str(caught.value)
    assert "copy" in (caught.value.beanie_hint or "").lower()


@pytest.mark.queryable_encryption
@pytest.mark.replica_set
async def test_collection_with_different_range_bounds_is_refused(qe):
    await require_server_version(qe.client, (8, 0))
    await init_on(qe, Patient, keys=KEYS)
    listing = await qe.command("listCollections", filter={"name": "Patient"})
    declared = listing["cursor"]["firstBatch"][0]["options"]["encryptedFields"]
    for field in declared["fields"]:
        if field["path"] == "age":
            field["queries"]["max"] = 99
    await qe.drop_collection("Patient")
    await qe.create_collection("Patient", encryptedFields=declared)
    with pytest.raises(InitError) as caught:
        await init_on(qe, Patient, keys=KEYS)
    assert "age" in str(caught.value)
    assert "other encrypted fields" in str(caught.value)
    assert "ssn" not in str(caught.value)
    assert "cannot change" in (caught.value.beanie_hint or "")


@pytest.mark.queryable_encryption
@pytest.mark.replica_set
async def test_collection_with_missing_encrypted_field_is_refused(qe):
    await require_server_version(qe.client, (8, 0))
    await init_on(qe, Patient, keys=KEYS)
    listing = await qe.command("listCollections", filter={"name": "Patient"})
    declared = listing["cursor"]["firstBatch"][0]["options"]["encryptedFields"]
    declared["fields"] = [f for f in declared["fields"] if f["path"] != "age"]
    await qe.drop_collection("Patient")
    await qe.create_collection("Patient", encryptedFields=declared)
    with pytest.raises(InitError) as caught:
        await init_on(qe, Patient, keys=KEYS)
    assert "age" in str(caught.value)
    assert "other encrypted fields" in str(caught.value)
    assert "cannot change" in (caught.value.beanie_hint or "")


@pytest.mark.queryable_encryption
@pytest.mark.replica_set
async def test_collection_creation_failure_is_init_error_with_replica_set_hint():
    async with AsyncMongoClient(server_dsn()) as probe:
        await require_replica_set(probe)
        await require_server_version(probe, (7, 0))
    app_name = unique_app_name()
    name = unique_database_name("qe_create_fail")
    async with (
        AsyncMongoClient(server_dsn(), appName=app_name) as admin_client,
        qe_client(name, app_name=app_name) as client,
    ):
        try:
            async with failpoint(
                admin_client,
                data={"failCommands": ["create"], "errorCode": 13},
            ):
                with pytest.raises(InitError) as caught:
                    await init_on(client[name], Patient, keys=KEYS)
            assert "replica set" in (caught.value.beanie_hint or "")
        finally:
            await admin_client.drop_database(name)


@pytest.mark.queryable_encryption
@pytest.mark.replica_set
async def test_equality_field_refuses_non_equality_operators(ready):
    for query in (
        Patient.ssn > "1",
        Patient.ssn != "111",
        In(Patient.ssn, ["111", "222"]),
    ):
        with pytest.raises(QueryError) as caught:
            await Patient.find(query).to_list()
        assert "Patient.ssn" in str(caught.value)
        assert "==" in str(caught.value)
        assert "equality only" in (caught.value.beanie_hint or "")


@pytest.mark.queryable_encryption
@pytest.mark.replica_set
async def test_range_field_refuses_not_equal_and_in(ready):
    for query in (Patient.age != 40, In(Patient.age, [17, 40])):
        with pytest.raises(QueryError) as caught:
            await Patient.find(query).to_list()
        assert "Patient.age" in str(caught.value)
        assert "cannot be used on it" in str(caught.value)
        assert "equality and ranges" in (caught.value.beanie_hint or "")


@pytest.mark.queryable_encryption
@pytest.mark.replica_set
async def test_value_outside_range_is_refused_on_insert(ready):
    with pytest.raises(UsageError) as caught:
        await Patient(name="old", ssn="555", age=200).insert()
    assert "QueryRange(0, 150)" in str(caught.value) or "150" in str(
        caught.value
    )
    assert "200" not in str(caught.value)
    assert "bounds" in (caught.value.beanie_hint or "")


@pytest.mark.queryable_encryption
@pytest.mark.replica_set
async def test_value_over_64_bits_is_refused_on_insert(ready):
    huge = 2**70
    with pytest.raises(UsageError) as caught:
        await Patient(name="big", ssn="6", age=huge).insert()
    assert "Patient.age" in str(caught.value)
    assert "cannot be stored" in str(caught.value)
    assert str(huge) not in str(caught.value)
    assert "bounds" in (caught.value.beanie_hint or "")


@pytest.mark.queryable_encryption
@pytest.mark.replica_set
async def test_out_of_range_value_on_query_is_refused(ready):
    with pytest.raises(QueryError) as caught:
        await Patient.find(Patient.age >= 200).to_list()
    assert "Patient.age" in str(caught.value)
    assert "outside" in str(caught.value)
    assert "200" not in str(caught.value)
    assert "bounds" in (caught.value.beanie_hint or "")


@pytest.mark.queryable_encryption
@pytest.mark.replica_set
async def test_none_wrong_type_and_bool_operands_in_query_are_refused(ready):
    with pytest.raises(QueryError) as none_err:
        await Patient.find(Eq(Patient.ssn, None)).to_list()
    assert "Patient.ssn" in str(none_err.value)
    assert "None" in str(none_err.value)
    assert "searched with a value" in (none_err.value.beanie_hint or "")
    with pytest.raises(QueryError) as type_err:
        await Patient.find(Patient.ssn == 5).to_list()
    assert "Patient.ssn" in str(type_err.value)
    assert "int" in str(type_err.value)
    assert "wrong type" in (type_err.value.beanie_hint or "")
    with pytest.raises(QueryError) as bool_err:
        await Patient.find(Eq(Patient.age, True)).to_list()
    assert "Patient.age" in str(bool_err.value)
    assert "bool" in str(bool_err.value)
    assert "wrong type" in (bool_err.value.beanie_hint or "")


@pytest.mark.queryable_encryption
@pytest.mark.replica_set
async def test_update_operator_on_queryable_field_is_refused(ready):
    with pytest.raises(UpdateError) as caught:
        await Patient.find_one(Patient.name == "ann").update(
            {"$set": {"age": 20}},
            response_type=UpdateResponse.UPDATE_RESULT,
        )
    assert "Patient.age" in str(caught.value)
    assert "plain value" in str(caught.value)
    assert "save()" in (caught.value.beanie_hint or "")


@pytest.mark.queryable_encryption
@pytest.mark.replica_set
async def test_update_returning_new_document_is_refused_with_replace_hint(
    ready,
):
    with pytest.raises(UpdateError) as caught:
        await Patient.find_one(Patient.name == "ann").update(
            Set({Patient.name: "anna"}),
            response_type=UpdateResponse.NEW_DOCUMENT,
        )
    hint = caught.value.beanie_hint or ""
    assert "replace()" in hint
    assert "OLD_DOCUMENT" in hint


@pytest.mark.queryable_encryption
@pytest.mark.replica_set
async def test_update_many_on_queryable_model_is_refused_before_server(ready):
    with pytest.raises(UpdateError) as caught:
        await Patient.find(Patient.name == "ann").update(
            Set({Patient.name: "x"})
        )
    assert "one at a time" in (caught.value.beanie_hint or "")


@pytest.mark.queryable_encryption
@pytest.mark.replica_set
async def test_bulk_writer_on_queryable_model_is_refused_before_server(ready):
    with pytest.raises(UsageError) as caught:
        async with BulkWriter() as writer:
            await Patient.insert_one(
                Patient(name="bw", ssn="8", age=3), bulk_writer=writer
            )
    assert "BulkWriter" in (caught.value.beanie_hint or "")


@pytest.mark.queryable_encryption
@pytest.mark.replica_set
async def test_wrong_root_key_is_refused_as_wrong_root(qe):
    await require_server_version(qe.client, (8, 0))
    await init_on(qe, Patient, keys=KEYS)
    with pytest.raises(InitError) as caught:
        await init_on(qe, Patient, keys=OTHER_KEYS)
    assert "Keys(root=" in (caught.value.beanie_hint or "")
    assert "outside" not in str(caught.value)


@pytest.mark.queryable_encryption
@pytest.mark.replica_set
async def test_refusal_on_second_model_leaves_no_collection_created_for_first(
    qe,
):
    await qe["existing_plain_records"].insert_one({"x": 1})

    class FirstQueuedRecord(Document):
        ssn: Annotated[str, Encrypted(MongoQueryable(Search.EQUALITY))]

        class Settings:
            name = "first_queued_records"

    class ExistingPlainRecord(Document):
        ssn: Annotated[str, Encrypted(MongoQueryable(Search.EQUALITY))]

        class Settings:
            name = "existing_plain_records"

    with pytest.raises(InitError) as caught:
        await init_on(qe, FirstQueuedRecord, ExistingPlainRecord, keys=KEYS)
    assert "plain collection" in str(caught.value)
    assert "copy" in (caught.value.beanie_hint or "").lower()
    assert "first_queued_records" not in await qe.list_collection_names()


@pytest.mark.queryable_encryption
@pytest.mark.replica_set
async def test_conflicting_encrypted_declarations_in_shared_collection_are_refused(
    qe,
):
    class SharedBase(Document):
        age: Annotated[int, Encrypted(MongoQueryable(QueryRange(0, 100)))]

        class Settings:
            name = "shared_qe_conflict"
            is_root = True

    class SharedVariant(SharedBase):
        age: Annotated[int, Encrypted(MongoQueryable(QueryRange(0, 200)))]

    with pytest.raises(InitError) as caught:
        await init_on(qe, SharedBase, SharedVariant, keys=KEYS)
    assert "declare it differently" in str(caught.value)
    assert "same Encrypted" in (caught.value.beanie_hint or "")


@pytest.mark.queryable_encryption
@pytest.mark.replica_set
async def test_sort_on_queryable_field_in_find_and_find_one_is_refused(ready):
    with pytest.raises(QueryError) as find_err:
        await Patient.find().sort(Patient.age).to_list()
    assert "Patient.age" in find_err.value.message
    assert "ciphertext" in find_err.value.message
    assert "sort the result" in (find_err.value.beanie_hint or "")
    with pytest.raises(QueryError) as one_err:
        await Patient.find_one(sort="-age")
    assert "Patient.age" in one_err.value.message
    assert "ciphertext" in one_err.value.message
    assert "sort the result" in (one_err.value.beanie_hint or "")


@pytest.mark.queryable_encryption
@pytest.mark.replica_set
async def test_raw_expr_on_queryable_model_is_refused(ready):
    with pytest.raises(QueryError) as caught:
        await Patient.find({"$expr": {"$gt": ["$age", 20]}}).to_list()
    assert "$expr" in caught.value.message
    assert "find(Model.field == value)" in (caught.value.beanie_hint or "")


@pytest.mark.queryable_encryption
@pytest.mark.replica_set
@pytest.mark.parametrize(
    "stage",
    [
        {"$match": {"age": {"$gt": 20}}},
        {"$sort": {"age": 1}},
        {"$group": {"_id": "$ssn"}},
        {"$match": {"$expr": {"$gt": ["$age", 20]}}},
    ],
)
async def test_raw_aggregate_stages_naming_queryable_field_are_refused(
    ready, stage
):
    with pytest.raises(QueryError) as caught:
        await Patient.aggregate([stage]).to_list()
    assert "Queryable Encryption" in str(caught.value)
    assert "find(Model.field == value)" in (caught.value.beanie_hint or "")


@pytest.mark.queryable_encryption
@pytest.mark.replica_set
async def test_sort_stage_after_find_on_queryable_field_is_refused(ready):
    with pytest.raises(QueryError) as caught:
        await (
            Patient.find(Patient.age >= 40)
            .aggregate([{"$sort": {"age": 1}}])
            .to_list()
        )
    assert "Patient.age" in str(caught.value)
    assert "$sort" in str(caught.value)
    assert "find(Model.field == value)" in (caught.value.beanie_hint or "")


@pytest.mark.queryable_encryption
@pytest.mark.replica_set
async def test_client_with_bypass_auto_encryption_true_is_refused(qe):
    await require_server_version(qe.client, (8, 0))
    async with qe_client(qe.name, bypass_auto_encryption=True) as client:
        with pytest.raises(InitError) as caught:
            await init_on(client[qe.name], Patient, keys=KEYS)
    text = str(caught.value)
    assert "Patient.ssn" in text
    assert "cannot read the encrypted fields" in text or (
        "does not decrypt" in text
    )
    assert "bypass_auto_encryption" in (caught.value.beanie_hint or "")


@pytest.mark.queryable_encryption
@pytest.mark.replica_set
@pytest.mark.parametrize("kind", ["wrong_key", "wrong_vault"])
async def test_client_with_wrong_key_or_wrong_vault_is_refused(qe, kind):
    await require_server_version(qe.client, (8, 0))
    other_db = unique_database_name("qe_other_vault")
    overrides: dict[str, Any] = (
        {"kms_providers": {"local": {"key": b"x" * 96}}}
        if kind == "wrong_key"
        else {"key_vault_namespace": f"{other_db}.__keyVault"}
    )
    try:
        async with qe_client(qe.name, **overrides) as client:
            with pytest.raises(InitError) as caught:
                await init_on(client[qe.name], Patient, keys=KEYS)
        hint = caught.value.beanie_hint or ""
        assert "auto_encryption_opts" in hint
        assert "bypass_query_analysis" in hint
    finally:
        if kind == "wrong_vault":
            async with AsyncMongoClient(server_dsn()) as cleaner:
                await cleaner.drop_database(other_db)
