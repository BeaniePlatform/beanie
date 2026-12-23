"""Queued insert behavior on `BulkWriter`: `_id` assignment at queue time,
retention on failure, `skip_actions` / `skip_actions_on` validation and hook
skipping, `validate_on_save` at queue time, revision id assignment on bulk
inserts, and embedding generation on queued inserts."""

from collections.abc import Iterator
from dataclasses import dataclass

import pytest
from bson import ObjectId
from pydantic import Field, ValidationError
from pymongo import InsertOne
from pymongo.errors import OperationFailure

from beanie import Document
from beanie.actions import (
    ActionDirections,
    Insert,
    SkipActionsOn,
    after_event,
    before_event,
)
from beanie.bulk import BulkWriter
from beanie.exceptions import (
    NotSupportedError,
    QueryError,
    RevisionConflictError,
)
from beanie.fields import VectorIndex
from tests.support.bulk_writer import configure_send_way
from tests.support.database import init

pytestmark = pytest.mark.feature

HOOK_LOG: list[tuple[str, object]] = []


@dataclass
class _EmbeddingResult:
    embeddings: list[list[float]]


class _LengthEmbedder:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    async def embed_documents(
        self, documents: str | list[str], *, settings: object = None
    ) -> _EmbeddingResult:
        texts = [documents] if isinstance(documents, str) else list(documents)
        self.calls.append(texts)
        return _EmbeddingResult([[float(len(t)), 0.0, 0.0] for t in texts])

    embed_query = embed_documents


EMBEDDER = _LengthEmbedder()


class Customer(Document):
    name: str


class NotedEntry(Document):
    text: str = ""

    @before_event(Insert)
    async def note_before(self) -> None:
        HOOK_LOG.append(("before", self.id))

    @after_event(Insert)
    async def note_after(self) -> None:
        HOOK_LOG.append(("after", self.id))


class ValidatedItem(Document):
    quantity: int = Field(default=0, ge=0)

    class Settings:
        validate_on_save = True


class VersionedNote(Document):
    sequence: int

    class Settings:
        use_revision = True


class PlainNote(Document):
    sequence: int


class SearchableNote(Document):
    text: str
    embedding: list[float] | None = None

    class Settings:
        use_state_management = True
        search_indexes = [
            VectorIndex(
                name="vec",
                path="embedding",
                dimensions=3,
                similarity="cosine",
                source="text",
                embedder=EMBEDDER,
                on_overflow="truncate",
            )
        ]


@pytest.fixture(autouse=True)
def reset_recorders() -> Iterator[None]:
    HOOK_LOG.clear()
    EMBEDDER.calls.clear()
    yield
    HOOK_LOG.clear()
    EMBEDDER.calls.clear()


def _invalid_item() -> ValidatedItem:
    return ValidatedItem.model_construct(quantity=-1)


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_insert_one_sets_the_id_when_queued(way: str) -> None:
    async with init(Customer) as env:
        await configure_send_way(env.client, way, Customer)
        writer = BulkWriter()
        customer = Customer(name="alice")
        assert customer.id is None
        await Customer.insert_one(customer, bulk_writer=writer)
        assert isinstance(customer.id, ObjectId)
        assert await Customer.count() == 0
        await writer.commit()
        stored = await Customer.get(customer.id)
        assert stored is not None
        assert stored.name == "alice"


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_the_id_in_the_queue_is_the_id_in_the_database(way: str) -> None:
    async with init(Customer) as env:
        await configure_send_way(env.client, way, Customer)
        writer = BulkWriter()
        first, second = Customer(name="alice"), Customer(name="bob")
        await Customer.insert_one(first, bulk_writer=writer)
        await Customer.insert_one(second, bulk_writer=writer)
        assert first.id is not None
        assert second.id is not None
        assert first.id != second.id
        await writer.commit()
        rows = await Customer.get_pymongo_collection().find().to_list()
        assert sorted(row["_id"] for row in rows) == sorted(
            [first.id, second.id]
        )


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_an_id_that_is_set_is_kept(way: str) -> None:
    async with init(Customer) as env:
        await configure_send_way(env.client, way, Customer)
        writer = BulkWriter()
        given = ObjectId()
        customer = Customer(id=given, name="alice")
        await Customer.insert_one(customer, bulk_writer=writer)
        assert customer.id == given
        await writer.commit()
        stored = await Customer.get(given)
        assert stored is not None
        assert stored.id == given


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_the_after_insert_hook_sees_the_id(way: str) -> None:
    async with init(NotedEntry) as env:
        await configure_send_way(env.client, way, NotedEntry)
        writer = BulkWriter()
        entry = NotedEntry(text="queued")
        await NotedEntry.insert_one(entry, bulk_writer=writer)
        assert [name for name, _ in HOOK_LOG] == ["before"]
        assert HOOK_LOG[0][1] is not None
        assert HOOK_LOG[0][1] == entry.id
        await writer.commit()
        assert [name for name, _ in HOOK_LOG] == ["before", "after"]
        assert HOOK_LOG[1][1] == entry.id


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_a_failed_write_leaves_the_id_on_the_object(way: str) -> None:
    async with init(Customer) as env:
        await configure_send_way(env.client, way, Customer)
        taken = ObjectId()
        await Customer.get_pymongo_collection().insert_one(
            {"_id": taken, "name": "existing"}
        )
        writer = BulkWriter()
        clash = Customer(id=taken, name="duplicate")
        lost = Customer(name="lost")
        await Customer.insert_one(clash, bulk_writer=writer)
        await Customer.insert_one(lost, bulk_writer=writer)
        with pytest.raises(OperationFailure) as caught:
            await writer.commit()
        assert "Applied collections: none" in str(caught.value)
        assert "E11000" in str(caught.value.__cause__)
        assert isinstance(lost.id, ObjectId)
        assert (
            await Customer.get_pymongo_collection().find_one({"_id": lost.id})
            is None
        )


async def test_a_queued_operation_carries_the_id() -> None:
    async with init(Customer):
        writer = BulkWriter()
        customer = Customer(name="alice")
        await Customer.insert_one(customer, bulk_writer=writer)
        (operation,) = writer.operations
        assert isinstance(operation, InsertOne)
        assert operation._doc["_id"] == customer.id


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_a_wrong_skip_actions_on_is_refused_and_nothing_is_queued(
    way: str,
) -> None:
    async with init(NotedEntry) as env:
        await configure_send_way(env.client, way, NotedEntry)
        writer = BulkWriter()
        with pytest.raises(QueryError, match="skip_actions_on") as caught:
            await NotedEntry.insert_one(
                NotedEntry(text="x"),
                bulk_writer=writer,
                skip_actions_on="bogus",
            )
        assert "SkipActionsOn.OWNER" in str(caught.value)
        assert "SkipActionsOn.OWNER" in caught.value.beanie_hint
        assert writer.operations == []
        assert HOOK_LOG == []


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_owner_and_links_with_a_list_is_refused(way: str) -> None:
    async with init(NotedEntry) as env:
        await configure_send_way(env.client, way, NotedEntry)
        writer = BulkWriter()
        with pytest.raises(QueryError) as caught:
            await NotedEntry.insert_one(
                NotedEntry(text="x"),
                bulk_writer=writer,
                skip_actions=[ActionDirections.BEFORE],
                skip_actions_on=SkipActionsOn.OWNER_AND_LINKS,
            )
        assert "skip_actions" in str(caught.value)
        assert "skip_actions_on" in str(caught.value)
        assert "skip_actions" in caught.value.beanie_hint
        assert "skip_actions_on" in caught.value.beanie_hint
        assert writer.operations == []
        assert HOOK_LOG == []


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_skip_before_skips_the_before_hook_of_the_owner(
    way: str,
) -> None:
    async with init(NotedEntry) as env:
        await configure_send_way(env.client, way, NotedEntry)
        writer = BulkWriter()
        entry = NotedEntry(text="x")
        await NotedEntry.insert_one(
            entry, bulk_writer=writer, skip_actions=[ActionDirections.BEFORE]
        )
        assert HOOK_LOG == []
        assert len(writer.operations) == 1
        await writer.commit()
        assert [name for name, _ in HOOK_LOG] == ["after"]


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_a_hook_named_in_the_list_is_skipped(way: str) -> None:
    async with init(NotedEntry) as env:
        await configure_send_way(env.client, way, NotedEntry)
        writer = BulkWriter()
        await NotedEntry.insert_one(
            NotedEntry(text="x"),
            bulk_writer=writer,
            skip_actions=["note_after"],
        )
        assert [name for name, _ in HOOK_LOG] == ["before"]
        await writer.commit()
        assert [name for name, _ in HOOK_LOG] == ["before"]


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
@pytest.mark.parametrize(
    "level", [SkipActionsOn.OWNER, SkipActionsOn.OWNER_AND_LINKS]
)
async def test_skip_actions_on_skips_every_hook_of_the_owner(
    way: str, level: SkipActionsOn
) -> None:
    async with init(NotedEntry) as env:
        await configure_send_way(env.client, way, NotedEntry)
        writer = BulkWriter()
        entry = NotedEntry(text="x")
        await NotedEntry.insert_one(
            entry, bulk_writer=writer, skip_actions_on=level
        )
        assert HOOK_LOG == []
        assert entry.id is not None
        assert len(writer.operations) == 1
        await writer.commit()
        assert HOOK_LOG == []
        assert await NotedEntry.get(entry.id) is not None


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_insert_one_with_a_writer_validates_when_queued(
    way: str,
) -> None:
    async with init(ValidatedItem) as env:
        await configure_send_way(env.client, way, ValidatedItem)
        writer = BulkWriter()
        with pytest.raises(ValidationError):
            await ValidatedItem.insert_one(_invalid_item(), bulk_writer=writer)
        assert writer.operations == []
        await writer.commit()
        assert await ValidatedItem.count() == 0


async def test_insert_one_without_a_writer_validates() -> None:
    async with init(ValidatedItem):
        with pytest.raises(ValidationError):
            await ValidatedItem.insert_one(_invalid_item())
        assert await ValidatedItem.count() == 0


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_a_valid_object_is_queued_and_stored(way: str) -> None:
    async with init(ValidatedItem) as env:
        await configure_send_way(env.client, way, ValidatedItem)
        writer = BulkWriter()
        item = ValidatedItem(quantity=2)
        await ValidatedItem.insert_one(item, bulk_writer=writer)
        assert len(writer.operations) == 1
        await writer.commit()
        assert await ValidatedItem.count() == 1


async def test_insert_many_sets_the_revision_id() -> None:
    async with init(VersionedNote):
        documents = [VersionedNote(sequence=i) for i in range(3)]
        assert all(d.beanie_state.revision_id is None for d in documents)
        await VersionedNote.insert_many(documents)
        assert all(d.beanie_state.revision_id is not None for d in documents)
        assert len({d.beanie_state.revision_id for d in documents}) == 3
        stored = await VersionedNote.find_all().to_list()
        assert {d.beanie_state.revision_id for d in stored} == {
            d.beanie_state.revision_id for d in documents
        }


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_insert_one_with_a_bulk_writer_sets_the_revision_id_at_commit(
    way: str,
) -> None:
    async with init(VersionedNote) as env:
        await configure_send_way(env.client, way, VersionedNote)
        document = VersionedNote(sequence=1)
        async with BulkWriter() as writer:
            await VersionedNote.insert_one(document, bulk_writer=writer)
            assert document.beanie_state.revision_id is None
        assert document.beanie_state.revision_id is not None
        stored = await VersionedNote.find_one(VersionedNote.sequence == 1)
        assert stored is not None
        assert (
            stored.beanie_state.revision_id
            == document.beanie_state.revision_id
        )


async def test_a_bulk_inserted_document_can_be_saved_with_revisions_on() -> (
    None
):
    async with init(VersionedNote):
        documents = [VersionedNote(sequence=i) for i in range(2)]
        await VersionedNote.insert_many(documents)
        first = (
            await VersionedNote.find(VersionedNote.sequence == 0).to_list()
        )[0]
        stale = (
            await VersionedNote.find(VersionedNote.sequence == 0).to_list()
        )[0]
        first.sequence = 10
        await first.save()
        reloaded = await VersionedNote.get(first.id)
        assert reloaded is not None
        assert reloaded.sequence == 10
        stale.sequence = 20
        with pytest.raises(RevisionConflictError) as caught:
            await stale.save()
        assert "revision_id" in str(caught.value)
        assert str(stale.id) in str(caught.value)
        assert "ignore_revision=True" in caught.value.beanie_hint


async def test_documents_without_use_revision_get_no_revision_id() -> None:
    async with init(PlainNote):
        documents = [PlainNote(sequence=1)]
        await PlainNote.insert_many(documents)
        assert documents[0].beanie_state.revision_id is None
        raw = await PlainNote.get_pymongo_collection().find_one(
            {"_id": documents[0].id}
        )
        assert raw is not None
        assert "revision_id" not in raw


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_insert_one_with_a_bulk_writer_embeds(way: str) -> None:
    async with init(SearchableNote, skip_search_indexes=True) as env:
        await configure_send_way(env.client, way, SearchableNote)
        document = SearchableNote(text="hello")
        async with BulkWriter() as writer:
            await SearchableNote.insert_one(document, bulk_writer=writer)
        assert document.embedding == [5.0, 0.0, 0.0]
        stored = await SearchableNote.find_one(SearchableNote.text == "hello")
        assert stored is not None
        assert stored.embedding == [5.0, 0.0, 0.0]
        assert EMBEDDER.calls == [["hello"]]


async def test_insert_with_bulk_writer_queues_and_returns_self() -> None:
    async with init(Customer):
        customer = Customer(name="ann")
        async with BulkWriter() as writer:
            returned = await customer.insert(bulk_writer=writer)
            assert returned is customer
            assert customer.id is not None
            assert await Customer.get(customer.id) is None
        stored = await Customer.get(customer.id)
        assert stored is not None
        assert stored.name == "ann"


async def test_insert_one_with_bulk_writer_returns_document() -> None:
    async with init(Customer):
        customer = Customer(name="bob")
        async with BulkWriter() as writer:
            returned = await Customer.insert_one(customer, bulk_writer=writer)
            assert returned is customer
            assert customer.id is not None
        stored = await Customer.get(customer.id)
        assert stored is not None
        assert stored.name == "bob"


async def test_insert_with_bulk_writer_refuses_session() -> None:
    async with init(Customer) as database:
        customer = Customer(name="cara")
        async with (
            database.client.start_session() as session,
            BulkWriter() as writer,
        ):
            with pytest.raises(NotSupportedError) as caught:
                await customer.insert(bulk_writer=writer, session=session)
            assert "session" in str(caught.value)
            assert "bulk_writer" in str(caught.value)
            assert "BulkWriter(session=session)" in caught.value.beanie_hint


async def test_insert_with_bulk_writer_forwards_skip_actions() -> None:
    async with init(NotedEntry):
        first = NotedEntry(text="skip-after")
        second = NotedEntry(text="skip-owner")
        async with BulkWriter() as writer:
            assert (
                await first.insert(
                    bulk_writer=writer, skip_actions=["note_after"]
                )
                is first
            )
            assert (
                await second.insert(
                    bulk_writer=writer, skip_actions_on=SkipActionsOn.OWNER
                )
                is second
            )
        assert [("before", first.id)] == HOOK_LOG
        assert await NotedEntry.get(first.id) is not None
        assert await NotedEntry.get(second.id) is not None


async def test_delete_with_bulk_writer_keeps_returning_none() -> None:
    async with init(Customer):
        customer = await Customer(name="dan").insert()
        async with BulkWriter() as writer:
            returned = await customer.delete(bulk_writer=writer)
            assert returned is None
        assert await Customer.get(customer.id) is None
