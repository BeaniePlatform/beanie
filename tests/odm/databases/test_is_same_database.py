"""Database equality, comparison, and `is_same_database()`.

Covers database identity across distinct client handles, `is_same_db`,
`collection_of`, `BulkWriter` with equal database objects, document binding
after refused vs post-write failures, and `is_same_database()` across
documents, queries, copies, unpickled instances, and clients.
"""

import copy
import pickle
from typing import Annotated, Any
from urllib.parse import urlsplit, urlunsplit

import pytest
from pymongo import AsyncMongoClient, ReadPreference, WriteConcern
from pymongo.errors import DuplicateKeyError

from beanie import Document
from beanie._odm.database_context import (
    add_known_database,
    collection_of,
    is_same_db,
)
from beanie.actions import Insert, after_event
from beanie.bulk import BulkWriter
from beanie.database import Database, add_database
from beanie.exceptions import (
    BeanieError,
    CollectionNotInitializedError,
    UsageError,
)
from beanie.fields import Indexed
from tests.support.database import (
    init_on,
    scratch_database,
    server_dsn,
    unique_database_name,
)
from tests.support.discard import discard

pytestmark = pytest.mark.feature


class UniqueEntry(Document):
    email: Annotated[str, Indexed(unique=True)]


class HookedEntry(Document):
    sequence: int = 0

    @after_event(Insert)
    async def explode(self) -> None:
        raise RuntimeError("after the write")


class Gadget(Document):
    label: str


class Widget(Document):
    label: str


class NeverInitialized(Document):
    label: str


def _alternate_address_dsn() -> str:
    """Build a DSN with a different port from MONGODB_DSN without hardcoding a host."""
    parts = urlsplit(server_dsn())
    host = parts.hostname or "127.0.0.1"
    other_port = (parts.port or 27017) + 1
    netloc = f"{host}:{other_port}"
    return urlunsplit(parts._replace(netloc=netloc))


@pytest.fixture
async def two_unique_databases():
    async with scratch_database("cmp_first") as first:
        client = first.client
        second = client[unique_database_name("cmp_second")]
        await init_on(first, UniqueEntry)
        await add_database(second, document_models=[UniqueEntry])
        try:
            yield first, second
        finally:
            await client.drop_database(second.name)


@pytest.fixture
async def two_databases():
    async with scratch_database("same_first") as first:
        client = first.client
        second = client[unique_database_name("same_second")]
        await init_on(first, Gadget, Widget)
        await add_database(second, document_models=[Gadget, Widget])
        try:
            yield first, second
        finally:
            await client.drop_database(second.name)


async def _load_gadget_from(database: Any, label: str) -> Gadget:
    async with Database(database):
        await Gadget(label=label).insert()
        found = await Gadget.find_one(Gadget.label == label)
        assert found is not None
        return found


async def test_a_refused_insert_does_not_bind_the_document_to_a_database(
    two_unique_databases,
):
    first, second = two_unique_databases
    await UniqueEntry(email="taken@example.test").insert()
    twin = UniqueEntry(email="taken@example.test")
    async with Database(first):
        with pytest.raises(DuplicateKeyError):
            await twin.insert()
    assert twin.remembered_database() is None
    async with Database(second):
        await twin.insert()
        assert (
            await UniqueEntry.find_one(
                UniqueEntry.email == "taken@example.test"
            )
            is not None
        )
    assert twin.remembered_database() is second


def test_two_objects_of_one_client_and_name_are_one_database(db):
    again = db.client[db.name]
    assert again is not db
    assert is_same_db(db, again)
    assert not is_same_db(db, db.client[unique_database_name("other")])


async def test_collection_of_takes_an_equal_database_for_the_default():
    async with scratch_database("col_eq") as database:
        await init_on(database, UniqueEntry)
        again = database.client[database.name]
        assert collection_of(UniqueEntry, again) is collection_of(UniqueEntry)


async def test_a_bulk_writer_takes_an_equal_database():
    async with scratch_database("bulk_eq") as database:
        await init_on(database, UniqueEntry)
        again = database.client[database.name]
        async with BulkWriter() as writer:
            await UniqueEntry.insert_one(
                UniqueEntry(email="bulk@example.test"), bulk_writer=writer
            )
        found = await UniqueEntry.find_one(
            UniqueEntry.email == "bulk@example.test"
        )
        assert found is not None
        async with Database(again):
            found.email = "bulk-updated@example.test"
            async with BulkWriter() as writer:
                await found.replace(bulk_writer=writer)
        assert (
            await UniqueEntry.find_one(
                UniqueEntry.email == "bulk-updated@example.test"
            )
            is not None
        )


async def test_a_failure_after_the_write_still_binds_the_document():
    async with scratch_database("hook_first") as first:
        client = first.client
        second = client[unique_database_name("hook_sec")]
        await init_on(first, HookedEntry)
        await add_database(second, document_models=[HookedEntry])
        try:
            document = HookedEntry()
            async with Database(second):
                with pytest.raises(RuntimeError, match="after the write"):
                    await document.insert()
            assert document.remembered_database() is second
            collection_name = HookedEntry.beanie_model.collection_name
            assert await second[collection_name].count_documents({}) == 1
        finally:
            await client.drop_database(second.name)


async def test_two_documents_of_one_database(two_databases):
    first, _ = two_databases
    one = await _load_gadget_from(first, "one")
    other = await _load_gadget_from(first, "other")
    assert one.is_same_database(other) is True


async def test_equal_data_in_two_databases_is_not_the_same_database(
    two_databases,
):
    first, second = two_databases
    left = await _load_gadget_from(first, "twin")
    right = await _load_gadget_from(second, "twin")
    right.id = left.id
    assert left == right
    assert left.is_same_database(right) is False


async def test_the_answer_is_symmetric(two_databases):
    first, second = two_databases
    left = await _load_gadget_from(first, "left")
    right = await _load_gadget_from(second, "right")
    assert left.is_same_database(right) == right.is_same_database(left)
    assert right.is_same_database(left) is False
    assert left.is_same_database(left) is True


async def test_unsaved_document_uses_the_default_database_of_its_class(
    two_databases,
):
    first, second = two_databases
    fresh = Gadget(label="fresh")
    assert (
        fresh.is_same_database(await _load_gadget_from(first, "in_first"))
        is True
    )
    assert (
        fresh.is_same_database(await _load_gadget_from(second, "in_second"))
        is False
    )


async def test_document_against_query(two_databases):
    first, second = two_databases
    in_first = await _load_gadget_from(first, "first_doc")
    in_second = await _load_gadget_from(second, "second_doc")
    assert in_first.is_same_database(Gadget.find()) is True
    assert in_second.is_same_database(Gadget.find()) is False
    async with Database(second):
        query = Gadget.find()
    assert in_second.is_same_database(query) is True
    assert query.is_same_database(in_second) is True
    assert query.is_same_database(in_first) is False


async def test_query_made_in_a_block_keeps_its_database_after_it(
    two_databases,
):
    _, second = two_databases
    outside = Gadget.find()
    async with Database(second):
        inside = Gadget.find()
    assert inside.is_same_database(outside) is False
    assert outside.is_same_database(inside) is False
    assert inside.is_same_database(Gadget.find()) is False


async def test_every_kind_of_query_has_the_method(two_databases):
    _, second = two_databases
    async with Database(second):
        other = Gadget.find()
    kinds = [
        Gadget.find(),
        Gadget.find_one(),
        discard(Gadget.find().update({"$set": {"label": "updated"}})),
        discard(Gadget.find().delete()),
        Gadget.find().aggregate([{"$match": {}}]),
    ]
    for query in kinds:
        assert query.is_same_database(Gadget.find()) is True
        assert query.is_same_database(other) is False


async def test_update_query_of_a_find_query_has_its_database(two_databases):
    _, second = two_databases
    async with Database(second):
        find = Gadget.find(Gadget.label == "alpha")
    update = discard(find.update({"$set": {"label": "beta"}}))
    assert update.is_same_database(find) is True
    assert find.is_same_database(update) is True
    assert update.is_same_database(Gadget.find()) is False


async def test_query_made_before_a_late_init_keeps_its_database():
    async with scratch_database("late_first") as first:
        client = first.client
        second = client[unique_database_name("late_second")]
        try:
            await init_on(first, Gadget)
            early = Gadget.find()
            await init_on(second, Gadget)
            assert early.is_same_database(Gadget.find()) is False
            assert (
                Gadget(label="fresh").is_same_database(Gadget.find()) is True
            )
        finally:
            await client.drop_database(second.name)


async def test_copies_of_a_document_share_the_database(two_databases):
    _, second = two_databases
    original = await _load_gadget_from(second, "copy_me")
    for copied in (copy.deepcopy(original), original.model_copy(deep=True)):
        assert copied.is_same_database(original) is True
        assert original.is_same_database(copied) is True
        assert copied.is_same_database(Gadget(label="plain")) is False


async def test_copies_of_a_query_share_the_database(two_databases):
    _, second = two_databases
    async with Database(second):
        original = Gadget.find()
    for copied in (copy.deepcopy(original), original.limit(3)):
        assert copied.is_same_database(original) is True
        assert copied.is_same_database(Gadget.find()) is False


async def test_unpickled_document_uses_the_default_database(two_databases):
    first, second = two_databases
    from_first = await _load_gadget_from(first, "first_pickled")
    from_second = await _load_gadget_from(second, "second_pickled")
    revived_first = pickle.loads(pickle.dumps(from_first))
    revived_second = pickle.loads(pickle.dumps(from_second))
    assert revived_first.is_same_database(from_first) is True
    assert revived_second.is_same_database(from_second) is False
    assert revived_second.is_same_database(from_first) is True


@pytest.mark.parametrize(
    "wrong",
    [None, "a text", 5, ["item"], object()],
    ids=["none", "text", "number", "list", "plain-object"],
)
async def test_a_wrong_argument_is_a_beanie_error(two_databases, wrong):
    document = await _load_gadget_from(two_databases[0], "wrong_arg")
    with pytest.raises(UsageError) as raised:
        document.is_same_database(wrong)
    assert isinstance(raised.value, BeanieError)
    assert "document" in str(raised.value)
    assert "query" in str(raised.value)
    assert "Pass a document or a query." in raised.value.beanie_hint
    with pytest.raises(UsageError) as query_raised:
        Gadget.find().is_same_database(wrong)
    assert "document" in str(query_raised.value)
    assert "query" in str(query_raised.value)
    assert "Pass a document or a query." in query_raised.value.beanie_hint


def test_a_database_object_is_not_accepted(two_databases):
    first, _ = two_databases
    with pytest.raises(UsageError) as raised:
        Gadget(label="plain").is_same_database(first)
    assert isinstance(raised.value, BeanieError)
    assert "document" in str(raised.value)
    assert "AsyncDatabase" in str(raised.value)
    assert "Pass a document or a query." in raised.value.beanie_hint


async def test_database_with_options_is_the_same_database(two_databases):
    first, _ = two_databases
    opted = first.with_options(
        write_concern=WriteConcern(w=1),
        read_preference=ReadPreference.PRIMARY,
    )
    assert is_same_db(first, opted) is True
    loaded = await _load_gadget_from(first, "with_opts")
    async with Database(opted):
        query_opted = Gadget.find()
    assert query_opted.is_same_database(Gadget.find()) is True
    assert loaded.is_same_database(query_opted) is True


async def test_separate_clients_of_one_address_and_name_are_the_same(
    two_databases,
):
    first, second = two_databases
    async with AsyncMongoClient(server_dsn()) as other_client:
        async with Database(other_client[first.name]):
            via_other_client = Gadget.find()
        assert via_other_client.is_same_database(Gadget.find()) is True
        async with Database(other_client[second.name]):
            elsewhere = Gadget.find()
        assert elsewhere.is_same_database(Gadget.find()) is False


async def test_the_same_name_on_another_address_is_not_the_same(two_databases):
    first, _ = two_databases
    async with AsyncMongoClient(_alternate_address_dsn()) as far_client:
        add_known_database([Gadget], far_client[first.name])
        async with Database(far_client[first.name]):
            far = Gadget.find()
        assert far.is_same_database(Gadget.find()) is False
        assert Gadget.find().is_same_database(far) is False


def test_a_class_without_init_has_no_default_database(two_databases):
    with pytest.raises(CollectionNotInitializedError) as raised:
        NeverInitialized(label="uninitialized").is_same_database(
            Gadget(label="initialized")
        )
    assert "NeverInitialized is not set up" in str(raised.value)
    assert "init_beanie" in raised.value.beanie_hint
    assert "NeverInitialized" in raised.value.beanie_hint


async def test_a_query_made_in_a_block_reads_that_database_after_it(
    two_databases,
):
    first, second = two_databases
    await _load_gadget_from(first, "only_in_first")
    await _load_gadget_from(second, "only_in_second")
    async with Database(second):
        query = Gadget.find()
    found = await query.to_list()
    assert [item.label for item in found] == ["only_in_second"]
    assert found[0].is_same_database(query) is True
    assert query.is_same_database(Gadget.find()) is False


async def test_documents_of_two_classes_in_one_database(two_databases):
    first, second = two_databases
    gadget = await _load_gadget_from(first, "first_gadget")
    async with Database(first):
        await Widget(label="first_widget").insert()
        widget = await Widget.find_one()
    async with Database(second):
        await Widget(label="second_widget").insert()
        other = await Widget.find_one()
    assert widget is not None
    assert other is not None
    assert gadget.is_same_database(widget) is True
    assert widget.is_same_database(gadget) is True
    assert gadget.is_same_database(other) is False
    assert other.is_same_database(gadget) is False
    assert Gadget.find().is_same_database(Widget.find()) is True
    async with Database(second):
        assert Widget.find().is_same_database(gadget) is False


async def test_collection_of_isolates_distinct_clients_to_same_database():
    async with scratch_database("col_client_iso") as first_db:
        await init_on(first_db, Gadget)
        default_collection = collection_of(Gadget)
        async with (
            AsyncMongoClient(server_dsn()) as other_client,
            AsyncMongoClient(server_dsn()) as third_client,
        ):
            other_db = other_client[first_db.name]
            third_db = third_client[first_db.name]
            add_known_database([Gadget], other_db)
            add_known_database([Gadget], third_db)
            other_collection = collection_of(Gadget, other_db)
            third_collection = collection_of(Gadget, third_db)
            assert other_collection is not default_collection
            assert other_collection.database.client is other_client
            assert third_collection is not default_collection
            assert third_collection is not other_collection
            assert third_collection.database.client is third_client
            assert default_collection.database.client is first_db.client


async def test_session_write_on_second_client_succeeds_without_invalid_operation():
    async with scratch_database("session_client_iso") as first_db:
        await init_on(first_db, Gadget)
        async with AsyncMongoClient(server_dsn()) as other_client:
            other_db = other_client[first_db.name]
            add_known_database([Gadget], other_db)
            async with (
                other_client.start_session() as session,
                Database(other_db),
            ):
                inserted = await Gadget(label="via-other-client").insert(
                    session=session
                )
                inserted.label = "saved-via-other-client"
                await inserted.save(session=session)
                loaded = await Gadget.find_one(
                    Gadget.id == inserted.id, session=session
                )
            assert loaded is not None
            assert loaded.label == "saved-via-other-client"
