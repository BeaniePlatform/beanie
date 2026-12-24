"""Feature tests for Queryable Encryption (`Encrypted(MongoQueryable(...))`)."""

from datetime import datetime
from typing import Annotated

import pytest
from bson import Int64
from pymongo import AsyncMongoClient
from pymongo.asynchronous.client_session import AsyncClientSession
from pymongo.encryption_options import AutoEncryptionOpts
from pymongo.errors import DuplicateKeyError

from beanie import Document
from beanie._encryption._prepare import _CLIENT_HINT
from beanie._encryption._queryable import bson_type_of, typed
from beanie._odm.fields.sensitive import sensitive_fields
from beanie._odm.queries.update import UpdateResponse
from beanie.actions import Insert, after_event, before_event
from beanie.exceptions import InitError
from beanie.fields import (
    Encrypted,
    Keys,
    Link,
    MongoQueryable,
    PydanticObjectId,
    QueryRange,
    Search,
    Sensitive,
    WriteRules,
    client_encryption_options,
)
from beanie.operators import And, Set
from tests.support.database import (
    dsn_with_database,
    init_on,
    require_replica_set,
    require_server_version,
    server_dsn,
    unique_database_name,
)
from tests.support.process import REPOSITORY

pytestmark = [pytest.mark.feature, pytest.mark.crypto]

ROOT = b"E4-ROOT-0123456789abcdefghijklmnop"
KEYS = Keys(root=ROOT)


class Patient(Document):
    name: str
    ssn: Annotated[str, Encrypted(MongoQueryable(Search.EQUALITY))]
    age: Annotated[int, Encrypted(MongoQueryable(QueryRange(0, 150)))]
    meta: dict[str, int] | None = None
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


class Reading(Document):
    code: Annotated[int, Encrypted(MongoQueryable(Search.EQUALITY))]


class FamilyPatient(Document):
    name: str
    ssn: Annotated[str, Encrypted(MongoQueryable(Search.EQUALITY))]

    class Settings:
        is_root = True


class PediatricPatient(FamilyPatient):
    code: Annotated[int, Encrypted(MongoQueryable(Search.EQUALITY))]


class LegacyPatient(Document):
    name: str
    ssn: str
    age: int

    class Settings:
        name = "qe_copy_source"


class MigratedPatient(Document):
    name: str
    ssn: Annotated[str, Encrypted(MongoQueryable(Search.EQUALITY))]
    age: Annotated[int, Encrypted(MongoQueryable(QueryRange(0, 150)))]

    class Settings:
        name = "qe_copy_target"


def qe_client(database_name: str) -> AsyncMongoClient:
    options = client_encryption_options(KEYS, database_name)
    return AsyncMongoClient(server_dsn(), auto_encryption_opts=options)


@pytest.fixture
async def qe():
    async with AsyncMongoClient(server_dsn()) as probe:
        await require_replica_set(probe)
        await require_server_version(probe, (7, 0))
    name = unique_database_name("qe_feat")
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


def names(found: list[Patient]) -> list[str]:
    return sorted(p.name for p in found)


def test_markers_are_values_with_equality_hashing_and_repr():
    assert MongoQueryable(Search.EQUALITY) == MongoQueryable(Search.EQUALITY)
    assert MongoQueryable(QueryRange(0, 9)) == MongoQueryable(QueryRange(0, 9))
    assert MongoQueryable(QueryRange(0, 9)) != MongoQueryable(
        QueryRange(0, 10)
    )
    assert MongoQueryable(Search.EQUALITY) != MongoQueryable(QueryRange(0, 9))
    assert hash(MongoQueryable(QueryRange(0, 9))) == hash(
        MongoQueryable(QueryRange(0, 9))
    )
    assert "QueryRange(min=0, max=9)" in repr(MongoQueryable(QueryRange(0, 9)))
    assert (
        Encrypted(MongoQueryable(Search.EQUALITY)).algorithm.name
        == "MongoQueryable"
    )


def test_bson_type_follows_python_type_and_search_kind():
    equality = Search.EQUALITY
    assert bson_type_of(str, equality) == "string"
    assert bson_type_of(int, equality) == "long"
    assert bson_type_of(datetime, equality) == "date"
    assert bson_type_of(float, equality) is None
    assert bson_type_of(str | None, equality) == "string"
    assert bson_type_of(int, QueryRange(0, 150)) == "int"
    assert bson_type_of(int, QueryRange(0, 2**40)) == "long"
    assert bson_type_of(float, QueryRange(0, 1)) is None
    assert (
        bson_type_of(
            datetime, QueryRange(datetime(2000, 1, 1), datetime(2001, 1, 1))
        )
        == "date"
    )
    assert bson_type_of(str, QueryRange(0, 5)) is None
    assert bson_type_of(int | str, equality) is None


def test_typed_converts_long_values_to_int64():
    assert isinstance(typed(5, "long"), Int64)
    assert not isinstance(typed(5, "int"), Int64)
    assert typed(5, "int") == 5
    assert typed("x", "string") == "x"


def test_queryable_field_is_registered_as_sensitive():
    marks = sensitive_fields(Patient)
    assert isinstance(marks["ssn"].marker.algorithm, MongoQueryable)


def test_docs_and_client_hint_describe_options_as_a_suggestion():
    page = (REPOSITORY / "docs" / "odm" / "encryption.md").read_text("utf-8")
    assert "client_encryption_options" in page
    assert "suggested" in page.lower()
    for word in ("TLS", "bypass_query_analysis", "key vault"):
        assert word in page, word
    assert "client_encryption_options" in _CLIENT_HINT
    assert "bypass_auto_encryption" in _CLIENT_HINT
    assert "bypass_auto_encryption" in page
    assert "suggest" in _CLIENT_HINT.lower()


@pytest.mark.queryable_encryption
@pytest.mark.replica_set
async def test_init_makes_collection_with_encrypted_fields_and_key_ids(qe):
    await require_server_version(qe.client, (8, 0))
    await init_on(qe, Patient, keys=KEYS)
    info = await qe.command("listCollections", filter={"name": "Patient"})
    fields = info["cursor"]["firstBatch"][0]["options"]["encryptedFields"][
        "fields"
    ]
    by_path = {f["path"]: f for f in fields}
    assert by_path["ssn"]["bsonType"] == "string"
    assert by_path["ssn"]["queries"]["queryType"] == "equality"
    assert by_path["age"]["bsonType"] == "int"
    assert by_path["age"]["queries"]["queryType"] == "range"
    assert by_path["age"]["queries"]["min"] == 0
    assert by_path["age"]["queries"]["max"] == 150
    assert by_path["seen"]["bsonType"] == "date"
    vault_keys = {
        k["keyAltNames"][0]: k["_id"] async for k in qe["__keyVault"].find({})
    }
    assert by_path["ssn"]["keyId"] == vault_keys["Patient.ssn"]
    assert by_path["age"]["keyId"] == vault_keys["Patient.age"]


@pytest.mark.queryable_encryption
@pytest.mark.replica_set
async def test_second_init_reuses_existing_collection_and_keys(qe):
    await require_server_version(qe.client, (8, 0))
    await init_on(qe, Patient, keys=KEYS)
    await init_on(qe, Patient, keys=KEYS)
    assert await qe["__keyVault"].count_documents({}) == 3


@pytest.mark.queryable_encryption
@pytest.mark.replica_set
async def test_rows_hold_ciphertext_and_read_returns_sensitive_values(ready):
    raw = await ready.client[ready.name]["Patient"].find_one({})
    assert raw is not None
    assert raw["name"] == "ann"
    async with AsyncMongoClient(server_dsn()) as plain:
        stored = await plain[ready.name]["Patient"].find_one({"name": "ann"})
    assert stored is not None
    assert stored["ssn"].subtype == 6
    assert stored["age"].subtype == 6
    assert b"111" not in bytes(stored["ssn"])
    found = await Patient.find_one(Patient.name == "ann")
    assert found is not None
    assert isinstance(found.ssn, Sensitive)
    assert found.ssn.reveal() == "111"
    assert found.age.reveal() == 17
    assert "111" not in repr(found)


@pytest.mark.queryable_encryption
@pytest.mark.replica_set
async def test_equality_search_finds_by_equality_field(ready):
    assert names(await Patient.find(Patient.ssn == "222").to_list()) == ["bob"]
    assert await Patient.find(Patient.ssn == "999").to_list() == []


@pytest.mark.queryable_encryption
@pytest.mark.replica_set
async def test_equality_and_range_searches_find_by_range_field(ready):
    assert names(await Patient.find(Patient.age == 40).to_list()) == ["bob"]
    assert names(await Patient.find(Patient.age >= 40).to_list()) == [
        "bob",
        "cy",
    ]
    assert names(await Patient.find(Patient.age > 40).to_list()) == ["cy"]
    assert names(await Patient.find(Patient.age < 40).to_list()) == ["ann"]
    assert names(await Patient.find(Patient.age <= 40).to_list()) == [
        "ann",
        "bob",
    ]
    assert names(
        await Patient.find(And(Patient.age >= 30, Patient.age <= 80)).to_list()
    ) == ["bob", "cy"]


@pytest.mark.queryable_encryption
@pytest.mark.replica_set
async def test_search_combines_queryable_and_plain_fields(ready):
    found = await Patient.find(
        Patient.name == "bob", Patient.ssn == "222", Patient.age >= 30
    ).to_list()
    assert names(found) == ["bob"]


@pytest.mark.queryable_encryption
@pytest.mark.replica_set
async def test_date_range_query_returns_matching_rows(ready):
    await Patient(
        name="dee", ssn="444", age=5, seen=datetime(2020, 5, 5)
    ).insert()
    found = await Patient.find(Patient.seen >= datetime(2020, 1, 1)).to_list()
    assert names(found) == ["dee"]


@pytest.mark.queryable_encryption
@pytest.mark.replica_set
async def test_queryable_answers_match_plain_control_set(ready):
    control = [("ann", "111", 17), ("bob", "222", 40), ("cy", "333", 70)]
    for low in (0, 17, 18, 40, 41, 70, 71, 150):
        expected = sorted(n for n, _, a in control if a >= low)
        got = names(await Patient.find(Patient.age >= low).to_list())
        assert got == expected, low
    for _, ssn, _ in control:
        expected = sorted(n for n, s, _ in control if s == ssn)
        assert names(await Patient.find(Patient.ssn == ssn).to_list()) == (
            expected
        )


@pytest.mark.queryable_encryption
@pytest.mark.replica_set
async def test_replace_updates_and_preserves_queryable_fields(ready):
    found = await Patient.find_one(Patient.name == "ann")
    assert found is not None
    found.name = "anna"
    await found.replace()
    again = await Patient.find_one(Patient.ssn == "111")
    assert again is not None
    assert again.name == "anna"
    assert again.age.reveal() == 17
    assert names(await Patient.find(Patient.age == 17).to_list()) == ["anna"]


@pytest.mark.queryable_encryption
@pytest.mark.replica_set
async def test_save_inserts_and_updates_queryable_document(ready):
    created = Patient(name="new", ssn="777", age=25)
    await created.save()
    found = await Patient.find_one(Patient.ssn == "777")
    assert found is not None
    assert found.name == "new"
    assert found.age.reveal() == 25
    found.name = "updated"
    await found.save()
    again = await Patient.find_one(Patient.age == 25)
    assert again is not None
    assert again.name == "updated"
    assert again.ssn.reveal() == "777"


@pytest.mark.queryable_encryption
@pytest.mark.replica_set
async def test_update_with_old_document_response_on_plain_field_works(ready):
    await Patient.find_one(Patient.name == "ann").update(
        Set({Patient.name: "annie"}),
        response_type=UpdateResponse.OLD_DOCUMENT,
    )
    assert names(await Patient.find(Patient.ssn == "111").to_list()) == [
        "annie"
    ]


@pytest.mark.queryable_encryption
@pytest.mark.replica_set
async def test_int_equality_field_round_trips_and_searches(qe):
    await init_on(qe, Reading, keys=KEYS)
    await Reading(code=7).insert()
    await Reading(code=8).insert()
    got = await Reading.find(Reading.code == 8).to_list()
    assert [r.code.reveal() for r in got] == [8]


@pytest.mark.queryable_encryption
@pytest.mark.replica_set
async def test_count_insert_many_update_delete_and_aggregate_work(ready):
    assert await Patient.find(Patient.age >= 0).count() == 3
    await Patient.insert_many(
        [Patient(name="d", ssn="4", age=4), Patient(name="e", ssn="5", age=5)]
    )
    assert await Patient.count() == 5
    await Patient.find_one(Patient.name == "d").update(
        Set({Patient.name: "dd"}), response_type=UpdateResponse.UPDATE_RESULT
    )
    assert names(await Patient.find(Patient.ssn == "4").to_list()) == ["dd"]
    await Patient.find(Patient.ssn == "5").delete()
    assert await Patient.count() == 4
    rows = await Patient.aggregate([{"$match": {"name": "ann"}}]).to_list()
    assert len(rows) == 1


@pytest.mark.queryable_encryption
@pytest.mark.replica_set
async def test_range_condition_is_preserved_alongside_explicit_and(ready):
    both = await Patient.find(
        {"age": {"$gte": 60}, "$and": [{"name": "bob"}]}
    ).to_list()
    assert both == []
    reversed_order = await Patient.find(
        {"$and": [{"name": "bob"}], "age": {"$gte": 60}}
    ).to_list()
    assert reversed_order == []
    assert names(
        await Patient.find(
            {"age": {"$gte": 30}, "$and": [{"name": "bob"}]}
        ).to_list()
    ) == ["bob"]


@pytest.mark.queryable_encryption
@pytest.mark.replica_set
async def test_document_family_shares_one_queryable_collection(qe):
    await init_on(qe, FamilyPatient, PediatricPatient, keys=KEYS)
    listing = await qe.command(
        "listCollections", filter={"name": "FamilyPatient"}
    )
    declared = listing["cursor"]["firstBatch"][0]["options"]["encryptedFields"]
    assert sorted(f["path"] for f in declared["fields"]) == ["code", "ssn"]
    await PediatricPatient(name="c", ssn="1", code=5).insert()
    found = await PediatricPatient.find(PediatricPatient.code == 5).to_list()
    assert [c.name for c in found] == ["c"]


@pytest.mark.queryable_encryption
@pytest.mark.replica_set
async def test_sort_on_plain_field_works(ready):
    rows = await Patient.find().sort(Patient.name).to_list()
    assert [row.name for row in rows] == ["ann", "bob", "cy"]


@pytest.mark.queryable_encryption
@pytest.mark.replica_set
async def test_aggregate_stage_on_plain_field_works(ready):
    rows = await Patient.aggregate(
        [{"$match": {"name": "ann"}}, {"$project": {"name": 1}}]
    ).to_list()
    assert [row["name"] for row in rows] == ["ann"]


@pytest.mark.queryable_encryption
@pytest.mark.replica_set
async def test_aggregate_stages_after_find_on_queryable_field_work(ready):
    older = (
        await Patient.find(Patient.age >= 40)
        .aggregate([{"$count": "n"}])
        .to_list()
    )
    assert older == [{"n": 2}]
    one = (
        await Patient.find(Patient.ssn == "111")
        .aggregate([{"$count": "n"}])
        .to_list()
    )
    assert one == [{"n": 1}]


@pytest.mark.queryable_encryption
@pytest.mark.replica_set
async def test_plain_dict_matching_queryable_field_name_is_not_refused(ready):
    rows = await Patient.aggregate(
        [{"$match": {"meta": {"age": 1}}}]
    ).to_list()
    assert rows == []


@pytest.mark.queryable_encryption
@pytest.mark.replica_set
async def test_connection_string_builds_client_that_searches():
    async with AsyncMongoClient(server_dsn()) as probe:
        await require_replica_set(probe)
        await require_server_version(probe, (8, 0))
    name = unique_database_name("qe_cs")
    try:
        await init_on(
            None,
            Patient,
            connection_string=dsn_with_database(name),
            keys=KEYS,
        )
        client = Patient.get_pymongo_database().client
        assert client.options.auto_encryption_opts is not None
        await Patient(name="ann", ssn="111", age=17).insert()
        found = await Patient.find(Patient.ssn == "111").to_list()
        assert [row.name for row in found] == ["ann"]
        older = await Patient.find(Patient.age < 30).to_list()
        assert [row.age.reveal() for row in older] == [17]
    finally:
        await Patient.get_pymongo_database().client.close()
        async with AsyncMongoClient(server_dsn()) as cleaner:
            await cleaner.drop_database(name)


@pytest.mark.queryable_encryption
@pytest.mark.replica_set
async def test_right_client_is_accepted_and_probe_leaves_no_row(qe):
    await require_server_version(qe.client, (8, 0))
    await init_on(qe, Patient, keys=KEYS)
    await Patient(name="a", ssn="1", age=1).insert()
    assert len(await Patient.find(Patient.ssn == "1").to_list()) == 1
    assert await Patient.get_pymongo_collection().count_documents({}) == 1


@pytest.mark.queryable_encryption
@pytest.mark.replica_set
async def test_copy_recipe_migrates_plain_collection_to_queryable(qe):
    await require_server_version(qe.client, (8, 0))
    await qe["qe_copy_source"].insert_many(
        [
            {"name": f"p{i}", "ssn": str(100 + i), "age": 10 + i}
            for i in range(5)
        ]
    )

    class SameCollectionPatient(Document):
        ssn: Annotated[str, Encrypted(MongoQueryable(Search.EQUALITY))]

        class Settings:
            name = "qe_copy_source"

    with pytest.raises(InitError) as caught:
        await init_on(qe, SameCollectionPatient, keys=KEYS)
    assert "plain collection" in caught.value.message

    await init_on(qe, LegacyPatient, MigratedPatient, keys=KEYS)
    batch: list[MigratedPatient] = []
    async for old in LegacyPatient.find():
        batch.append(
            MigratedPatient(id=old.id, **old.model_dump(exclude={"id"}))
        )
        if len(batch) == 2:
            await MigratedPatient.insert_many(batch)
            batch = []
    if batch:
        await MigratedPatient.insert_many(batch)
    assert await MigratedPatient.count() == await LegacyPatient.count() == 5
    found = await MigratedPatient.find(MigratedPatient.ssn == "103").to_list()
    assert [row.name for row in found] == ["p3"]
    older = await MigratedPatient.find(MigratedPatient.age >= 13).to_list()
    assert sorted(row.name for row in older) == ["p3", "p4"]
    await LegacyPatient.get_pymongo_collection().drop()
    assert await MigratedPatient.count() == 5


@pytest.mark.queryable_encryption
@pytest.mark.replica_set
async def test_client_encryption_options_builds_accepted_client():
    async with AsyncMongoClient(server_dsn()) as probe:
        await require_replica_set(probe)
        await require_server_version(probe, (8, 0))
    name = unique_database_name("qe_opts")
    options = client_encryption_options(KEYS, name)
    assert isinstance(options, AutoEncryptionOpts)
    async with AsyncMongoClient(
        server_dsn(), auto_encryption_opts=options
    ) as client:
        try:
            await init_on(client[name], Patient, keys=KEYS)
            await Patient(name="a", ssn="1", age=1).insert()
            found = await Patient.find(Patient.ssn == "1").to_list()
            assert [row.name for row in found] == ["a"]
        finally:
            await client.drop_database(name)


class Vault(Document):
    owner: str
    ssn: Annotated[str, Encrypted(MongoQueryable(Search.EQUALITY))]


class Folder(Document):
    vault: Link[Vault]


RACED_AFTER: list[PydanticObjectId] = []
RACE_SESSIONS: list[AsyncClientSession] = []


class RacedVault(Document):
    ssn: Annotated[str, Encrypted(MongoQueryable(Search.EQUALITY))]

    @before_event(Insert)
    async def let_another_writer_win(self):
        # another client stores the same id after the check of the cascade
        session = RACE_SESSIONS[-1] if RACE_SESSIONS else None
        await self.get_pymongo_collection().insert_one(
            {"_id": self.id}, session=session
        )

    @after_event(Insert)
    async def note_the_write(self):
        RACED_AFTER.append(self.id)


class RacedFolder(Document):
    vault: Link[RacedVault]


async def init_vaults(database) -> None:
    await init_on(database, Vault, Folder, keys=KEYS)
    await Vault.get_pymongo_collection().create_index("owner", unique=True)


@pytest.mark.queryable_encryption
@pytest.mark.replica_set
async def test_a_cascade_inserts_a_new_linked_document_with_its_own_id(qe):
    await init_vaults(qe)
    vault = Vault(id=PydanticObjectId(), owner="ann", ssn="111")

    await Folder(vault=vault).insert(link_rule=WriteRules.WRITE)

    assert (await Vault.get(vault.id)).ssn == "111"


@pytest.mark.queryable_encryption
@pytest.mark.replica_set
async def test_a_cascade_inserts_it_in_a_transaction(qe):
    await init_vaults(qe)
    vault = Vault(id=PydanticObjectId(), owner="ann", ssn="111")

    async with (
        qe.client.start_session() as session,
        await session.start_transaction(),
    ):
        await Folder(vault=vault).insert(
            link_rule=WriteRules.WRITE, session=session
        )

    assert (await Vault.get(vault.id)).ssn == "111"


@pytest.mark.queryable_encryption
@pytest.mark.replica_set
async def test_a_cascade_leaves_a_stored_linked_document(qe):
    await init_vaults(qe)
    vault = await Vault(owner="ann", ssn="111").insert()

    await Folder(vault=Vault(id=vault.id, owner="eve", ssn="999")).insert(
        link_rule=WriteRules.WRITE
    )

    assert (await Vault.get(vault.id)).ssn == "111"


@pytest.mark.queryable_encryption
@pytest.mark.replica_set
async def test_a_clash_of_the_new_linked_document_with_another_row_raises(qe):
    await init_vaults(qe)
    await Vault(owner="ann", ssn="111").insert()
    vault = Vault(id=PydanticObjectId(), owner="ann", ssn="222")

    with pytest.raises(DuplicateKeyError):
        await Folder(vault=vault).insert(link_rule=WriteRules.WRITE)

    assert await Folder.all().count() == 0


@pytest.mark.queryable_encryption
@pytest.mark.replica_set
async def test_a_cascade_leaves_a_row_stored_while_it_ran(qe):
    await init_on(qe, RacedVault, RacedFolder, keys=KEYS)
    vault = RacedVault(id=PydanticObjectId(), ssn="late")

    await RacedFolder(vault=vault).insert(link_rule=WriteRules.WRITE)

    row = await RacedVault.get_pymongo_collection().find_one({"_id": vault.id})
    assert row == {"_id": vault.id}
    assert await RacedFolder.all().count() == 1
    assert vault.id not in RACED_AFTER


async def insert_in_a_transaction(client, folder) -> None:
    async with (
        client.start_session() as session,
        await session.start_transaction(),
    ):
        # the hook of the vault writes its row in this transaction
        RACE_SESSIONS.append(session)
        try:
            await folder.insert(link_rule=WriteRules.WRITE, session=session)
        finally:
            RACE_SESSIONS.pop()


@pytest.mark.queryable_encryption
@pytest.mark.replica_set
async def test_a_duplicate_id_in_a_transaction_is_not_hidden(qe):
    await init_on(qe, RacedVault, RacedFolder, keys=KEYS)
    vault = RacedVault(id=PydanticObjectId(), ssn="late")

    with pytest.raises(DuplicateKeyError):
        await insert_in_a_transaction(qe.client, RacedFolder(vault=vault))

    assert await RacedFolder.all().count() == 0
