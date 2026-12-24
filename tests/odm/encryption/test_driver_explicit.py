"""Feature tests for driver explicit encryption (`Encrypted(MongoExplicit())`)."""

import asyncio
from typing import Annotated

import bson
import pytest
from bson import Binary
from pymongo import AsyncMongoClient

import beanie._encryption._rows as rows
from beanie import Document
from beanie._encryption import _driver
from beanie.exceptions import (
    InitError,
    QueryError,
    StateError,
    StoredDataError,
    UpdateError,
)
from beanie.fields import (
    AesGcm256,
    Encrypted,
    Keys,
    MongoExplicit,
    MongoQueryable,
    Search,
    Sensitive,
    client_encryption_options,
)
from tests.ci.optional_imports import raised
from tests.support.database import (
    init,
    init_on,
    require_replica_set,
    require_server_version,
    scratch_database,
    server_dsn,
    unique_database_name,
)
from tests.support.failpoint import failpoint, unique_app_name

pytestmark = [pytest.mark.feature, pytest.mark.crypto]

ROOT = b"E4-ROOT-0123456789abcdefghijklmnop"
OTHER_ROOT = b"OTHER-ROOT-0123456789abcdefghijklmn"
KEYS = Keys(root=ROOT)
OTHER_KEYS = Keys(root=OTHER_ROOT)
VAULT = "__keyVault"


class SecretNote(Document):
    title: str
    body: Annotated[str, Encrypted(MongoExplicit())]
    other: Annotated[str, Encrypted(MongoExplicit(), key="others")] | None = (
        None
    )
    own: Annotated[str, Encrypted(AesGcm256())] | None = None


def make_note(title: str = "n1", **more) -> SecretNote:
    return SecretNote(title=title, body="secret-" + title, **more)


def test_the_algorithm_is_a_value_with_the_name_and_equality():
    assert MongoExplicit() == MongoExplicit()
    assert MongoExplicit() != AesGcm256()
    assert repr(MongoExplicit()) == "MongoExplicit()"
    assert Encrypted(MongoExplicit()).algorithm.name == "MongoExplicit"


async def test_the_row_holds_driver_ciphertext_and_never_the_plain_value():
    async with init(SecretNote, keys=KEYS):
        await make_note().insert()
        row = await SecretNote.get_pymongo_collection().find_one({})
        assert row is not None
        assert isinstance(row["body"], Binary)
        assert row["body"].subtype == 6
        assert b"secret-n1" not in bytes(row["body"])
        assert row["title"] == "n1"


async def test_a_read_gives_the_wrapped_value():
    async with init(SecretNote, keys=KEYS):
        made = await make_note(other="o1", own="w1").insert()
        found = await SecretNote.get(made.id)
        assert found is not None
        assert isinstance(found.body, Sensitive)
        assert found.body.reveal() == "secret-n1"
        assert found.other is not None
        assert found.other.reveal() == "o1"
        assert found.own is not None
        assert found.own.reveal() == "w1"
        assert "secret" not in repr(found)


async def test_the_same_value_gives_other_ciphertext_each_time():
    async with init(SecretNote, keys=KEYS):
        await make_note("a").insert()
        await SecretNote(title="b", body="secret-a").insert()
        rows_found = [
            r async for r in SecretNote.get_pymongo_collection().find({})
        ]
        assert len(rows_found) == 2
        assert bytes(rows_found[0]["body"]) != bytes(rows_found[1]["body"])


async def test_a_save_after_a_read_writes_the_value_again():
    async with init(SecretNote, keys=KEYS):
        made = await make_note().insert()
        found = await SecretNote.get(made.id)
        assert found is not None
        found.title = "changed"
        await found.save()
        again = await SecretNote.get(made.id)
        assert again is not None
        assert again.title == "changed"
        assert again.body.reveal() == "secret-n1"


async def test_a_data_key_is_made_once_per_name_in_the_key_vault():
    async with init(SecretNote, keys=KEYS) as db:
        vault_keys = [k async for k in db.database[VAULT].find({})]
        names = sorted(
            name for key in vault_keys for name in key["keyAltNames"]
        )
        assert names == ["SecretNote.body", "others"]
        await init_on(db.database, SecretNote, keys=KEYS)
        assert await db.database[VAULT].count_documents({}) == 2


async def test_two_starts_at_once_make_one_key_each():
    async with scratch_database("enc_explicit_race") as database:

        async def start():
            await init_on(database, SecretNote, keys=KEYS)

        await asyncio.gather(start(), start(), start())
        assert await database[VAULT].count_documents({}) == 2


async def test_the_data_key_is_stored_wrapped_not_plain():
    async with init(SecretNote, keys=KEYS) as db:
        key = await db.database[VAULT].find_one(
            {"keyAltNames": "SecretNote.body"}
        )
        assert key is not None
        assert key["masterKey"] == {"provider": "local"}
        assert isinstance(key["keyMaterial"], bytes | Binary)
        assert len(bytes(key["keyMaterial"])) > 96


async def test_another_root_cannot_read_what_a_root_wrote():
    async with scratch_database("enc_explicit_root") as database:
        await init_on(database, SecretNote, keys=KEYS)
        await make_note().insert()
        with pytest.raises(InitError) as caught:
            await init_on(database, SecretNote, keys=OTHER_KEYS)
        assert "Keys(root=" in (caught.value.beanie_hint or "")
        assert "secret" not in str(caught.value)


async def test_a_value_moved_to_another_field_is_refused():
    async with init(SecretNote, keys=KEYS):
        await make_note(other="o1").insert()
        collection = SecretNote.get_pymongo_collection()
        row = await collection.find_one({})
        assert row is not None
        await collection.update_one(
            {"_id": row["_id"]}, {"$set": {"other": row["body"]}}
        )
        with pytest.raises(StoredDataError) as caught:
            await SecretNote.get(row["_id"])
        assert "SecretNote.other" in str(caught.value)
        assert "another field" in str(caught.value)
        assert "copied from one field to another" in (
            caught.value.beanie_hint or ""
        )
        assert "secret" not in str(caught.value)


async def test_a_plain_value_in_the_row_is_a_stored_data_error():
    async with init(SecretNote, keys=KEYS):
        await make_note().insert()
        await SecretNote.get_pymongo_collection().update_one(
            {}, {"$set": {"body": "plain"}}
        )
        with pytest.raises(StoredDataError) as caught:
            await SecretNote.find_one()
        assert "SecretNote.body" in str(caught.value)
        assert "without encryption" in str(caught.value)
        assert "plain" not in str(caught.value)
        assert "writing the document again" in (caught.value.beanie_hint or "")


async def test_a_ciphertext_of_the_own_backend_is_refused_in_a_driver_field():
    async with init(SecretNote, keys=KEYS):
        await make_note(own="w1").insert()
        collection = SecretNote.get_pymongo_collection()
        row = await collection.find_one({})
        assert row is not None
        await collection.update_one(
            {"_id": row["_id"]}, {"$set": {"body": row["own"]}}
        )
        with pytest.raises(StoredDataError) as caught:
            await SecretNote.get(row["_id"])
        assert "SecretNote.body" in str(caught.value)
        assert "not stored as driver ciphertext" in str(caught.value)
        assert "migrate it" in (caught.value.beanie_hint or "")


async def test_a_search_on_a_driver_field_is_refused_with_a_hint():
    async with init(SecretNote, keys=KEYS):
        with pytest.raises(QueryError) as caught:
            await SecretNote.find(SecretNote.body == "secret-n1").to_list()
        assert "MongoExplicit" in str(caught.value)
        assert "cannot be searched" in str(caught.value)
        assert "AesSiv" in (caught.value.beanie_hint or "")


async def test_an_update_operator_on_a_driver_field_is_refused():
    async with init(SecretNote, keys=KEYS):
        made = await make_note().insert()
        with pytest.raises(UpdateError) as caught:
            await made.update({"$set": {"body": "plain-text"}})
        assert "SecretNote.body" in str(caught.value)
        assert "plain value" in str(caught.value)
        assert "save()" in (caught.value.beanie_hint or "")


async def test_a_collection_with_a_plain_value_is_refused_at_init():
    async with scratch_database("enc_explicit_plain") as database:
        await database["SecretNote"].insert_one(
            {"title": "x", "body": "plain"}
        )
        with pytest.raises(InitError) as caught:
            await init_on(database, SecretNote, keys=KEYS)
        assert "plain" not in str(caught.value)
        assert "Keys(root=" in (caught.value.beanie_hint or "")


def test_without_pymongocrypt_init_says_how_to_install_it():
    found = raised(
        {"pymongocrypt"},
        """
        import asyncio, os
        from typing import Annotated
        from uuid import uuid4
        from pymongo import AsyncMongoClient
        from beanie import Document, init_beanie
        from beanie.exceptions import MissingDependencyError
        from beanie.fields import Encrypted, Keys, MongoExplicit

        class SecretNote(Document):
            title: str
            body: Annotated[str, Encrypted(MongoExplicit())]

        async def main():
            dsn = os.environ["MONGODB_DSN"]
            name = f"beanie_enc_{uuid4().hex[:12]}"
            async with AsyncMongoClient(dsn) as client:
                database = client[name]
                try:
                    await init_beanie(
                        database=database,
                        document_models=[SecretNote],
                        keys=Keys(root=b"E4-ROOT-0123456789abcdefghijklmnop"),
                    )
                except MissingDependencyError:
                    assert not await database["__keyVault"].count_documents({})
                    raise
                finally:
                    await client.drop_database(name)

        asyncio.run(main())
        """,
    )
    assert found is not None
    assert found["kind"] == "MissingDependencyError"
    assert "beanie[encryption]" in found["hint"]


async def test_a_failed_init_leaves_the_model_without_keys():
    async with scratch_database("enc_explicit_forget") as database:
        await init_on(database, SecretNote, keys=OTHER_KEYS)
        await make_note().insert()
        with pytest.raises(InitError):
            await init_on(database, SecretNote, keys=KEYS)
        with pytest.raises(StateError) as caught:
            rows.encrypt_row(SecretNote, {"body": "x"})
        assert "Keys(root=" in (caught.value.beanie_hint or "")


async def test_a_key_made_by_another_start_in_between_is_read_not_doubled():
    async with scratch_database("enc_explicit_dup") as database:
        backend = _driver.DriverBackend(KEYS)
        vault = database[VAULT]
        await vault.create_index(
            "keyAltNames",
            unique=True,
            partialFilterExpression={"keyAltNames": {"$exists": True}},
        )
        other = _driver.DriverBackend(KEYS)
        first = await other._make(vault, "SecretNote.body")
        second = await backend._make(vault, "SecretNote.body")
        assert second["_id"] == first["_id"]
        assert await vault.count_documents({}) == 1


async def test_a_vault_that_cannot_be_written_is_an_init_error():
    app_name = unique_app_name()
    name = unique_database_name("enc_vault_fail")
    async with AsyncMongoClient(server_dsn(), appName=app_name) as client:
        try:
            async with failpoint(
                client,
                data={"failCommands": ["createIndexes"], "errorCode": 13},
            ):
                with pytest.raises(InitError) as caught:
                    await init_on(client[name], SecretNote, keys=KEYS)
            assert VAULT in (caught.value.beanie_hint or "")
        finally:
            await client.drop_database(name)


def test_the_memory_answers_no_kms_no_schema_and_no_marking():
    memory = _driver._callback_class()()
    with pytest.raises(StateError) as kms_err:
        memory.kms_request(None)
    assert "KMS" in str(kms_err.value)
    assert "local KMS" in (kms_err.value.beanie_hint or "")
    with pytest.raises(StateError) as mark_err:
        memory.mark_command("db", b"")
    assert "marking" in str(mark_err.value)
    assert "explicit encryption" in (mark_err.value.beanie_hint or "")
    assert memory.collection_info("db", b"") is None
    assert memory.close() is None
    assert memory.bson_encode({"a": 1}) == bson.encode({"a": 1})


def test_a_key_request_by_id_or_by_name_finds_the_documents():
    memory = _driver._callback_class()()
    memory.documents = [
        {"_id": 1, "keyAltNames": ["a"]},
        {"_id": 2, "keyAltNames": ["b"]},
        {"_id": 3},
    ]
    by_id = bson.encode({"$or": [{"_id": {"$in": [2]}}]})
    assert [bson.decode(d)["_id"] for d in memory.fetch_keys(by_id)] == [2]
    by_name = bson.encode({"keyAltNames": {"$in": ["a"]}})
    assert [bson.decode(d)["_id"] for d in memory.fetch_keys(by_name)] == [1]
    single = bson.encode({"keyAltNames": "b"})
    assert [bson.decode(d)["_id"] for d in memory.fetch_keys(single)] == [2]


def test_the_local_key_has_the_size_the_driver_takes_and_depends_on_the_root():
    first = _driver.local_key(KEYS)
    assert len(first) == _driver.LOCAL_KEY_SIZE
    assert _driver.local_key(OTHER_KEYS) != first


def test_the_local_key_says_how_to_install_cryptography():
    found = raised(
        {"cryptography"},
        """
        from beanie._encryption import _driver
        from beanie.fields import Keys
        _driver.local_key(Keys(root=b"E4-ROOT-0123456789abcdefghijklmnop"))
        """,
    )
    assert found is not None
    assert found["kind"] == "MissingDependencyError"
    assert "beanie[encryption]" in found["hint"]


async def test_a_wrong_root_in_the_probe_turns_driver_state_error_into_init_error():
    async with scratch_database("enc_explicit_probe") as database:
        await init_on(database, SecretNote, keys=OTHER_KEYS)
        with pytest.raises(InitError) as caught:
            await init_on(database, SecretNote, keys=KEYS)
        assert "cannot be encrypted" in str(caught.value)
        assert "Keys(root=" in (caught.value.beanie_hint or "")


async def test_a_ciphertext_changed_in_the_database_is_a_stored_data_error():
    async with init(SecretNote, keys=KEYS):
        made = await make_note().insert()
        collection = SecretNote.get_pymongo_collection()
        row = await collection.find_one({})
        assert row is not None
        damaged = bytearray(bytes(row["body"]))
        damaged[-3] ^= 0xFF
        await collection.update_one(
            {"_id": row["_id"]}, {"$set": {"body": Binary(bytes(damaged), 6)}}
        )
        with pytest.raises(StoredDataError) as caught:
            await SecretNote.get(made.id)
        assert "SecretNote.body" in str(caught.value)
        assert "Keys(root=" in (caught.value.beanie_hint or "")


async def test_a_client_with_standard_uuids_starts_twice_and_reads():
    name = unique_database_name("enc_std_uuid")
    async with AsyncMongoClient(
        server_dsn(), uuidRepresentation="standard"
    ) as client:
        standard = client[name]
        try:
            await init_on(standard, SecretNote, keys=KEYS)
            made = await make_note().insert()
            await init_on(standard, SecretNote, keys=KEYS)
            found = await SecretNote.get(made.id)
            assert found is not None
            assert found.body.reveal() == "secret-n1"
            assert await standard[VAULT].count_documents({}) == 2
        finally:
            await client.drop_database(name)


async def test_driver_ciphertext_in_an_own_backend_field_says_so():
    async with init(SecretNote, keys=KEYS):
        await make_note(own="w1").insert()
        collection = SecretNote.get_pymongo_collection()
        row = await collection.find_one({})
        assert row is not None
        await collection.update_one(
            {"_id": row["_id"]}, {"$set": {"own": row["body"]}}
        )
        with pytest.raises(StoredDataError) as caught:
            await SecretNote.get(row["_id"])
        assert "driver encryption" in str(caught.value)
        assert "newer Beanie" not in str(caught.value)
        assert "migrate" in (caught.value.beanie_hint or "")


class SharedQueryable(Document):
    label: str
    code: Annotated[str, Encrypted(MongoQueryable(Search.EQUALITY))]


async def test_explicit_works_on_a_client_with_auto_encryption_opts():
    async with AsyncMongoClient(server_dsn()) as probe:
        await require_replica_set(probe)
        await require_server_version(probe, (7, 0))
    name = unique_database_name("enc_explicit_auto")
    options = client_encryption_options(KEYS, name)
    async with AsyncMongoClient(
        server_dsn(), auto_encryption_opts=options
    ) as client:
        database = client[name]
        try:
            await init_on(database, SharedQueryable, SecretNote, keys=KEYS)
            made = await make_note(other="o1", own="w1").insert()
            found = await SecretNote.find_one(SecretNote.id == made.id)
            assert found is not None
            assert found.body.reveal() == "secret-n1"
            assert found.other is not None
            assert found.other.reveal() == "o1"
            assert found.own is not None
            assert found.own.reveal() == "w1"

            # re-init runs check_stored against auto-decrypted rows
            await init_on(database, SharedQueryable, SecretNote, keys=KEYS)

            # save still re-encrypts cleanly
            found.title = "updated"
            await found.save()
            again = await SecretNote.get(made.id)
            assert again is not None
            assert again.title == "updated"
            assert again.body.reveal() == "secret-n1"

            # plaintext tampering is still refused
            await SecretNote.get_pymongo_collection().update_one(
                {"_id": made.id}, {"$set": {"body": "plain"}}
            )
            with pytest.raises(StoredDataError) as plain_err:
                await SecretNote.get(made.id)
            assert "without encryption" in str(plain_err.value)

            # field-swap tampering is still refused
            fresh = await make_note("n2", other="o2").insert()
            async with AsyncMongoClient(server_dsn()) as plain_client:
                raw_coll = plain_client[name][
                    SecretNote.get_pymongo_collection().name
                ]
                raw_row = await raw_coll.find_one({"_id": fresh.id})
                assert raw_row is not None
                await raw_coll.update_one(
                    {"_id": fresh.id}, {"$set": {"other": raw_row["body"]}}
                )
            with pytest.raises(StoredDataError) as swap_err:
                await SecretNote.get(fresh.id)
            assert "another field" in str(swap_err.value)
        finally:
            await client.drop_database(name)


async def test_forged_context_dict_without_auto_encryption_is_refused():
    async with init(SecretNote, keys=KEYS):
        made = await make_note().insert()
        await SecretNote.get_pymongo_collection().update_one(
            {"_id": made.id},
            {"$set": {"body": {"c": "SecretNote.body", "v": "forged"}}},
        )
        with pytest.raises(StoredDataError) as caught:
            await SecretNote.get(made.id)
        assert "without encryption" in str(caught.value)
