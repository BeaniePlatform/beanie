"""Unit rules of `beanie._odm.database_context`.

Covers database resolution precedence, `database_to_remember`, `collection_of`
lookup and caching, `check_same_database`, `DatabaseRef` copy/equality/pickle
semantics, `use_database` input validation and nesting, `bound_database`,
`adopt`, and `bound_to`.
"""

import copy
import pickle
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import pytest
from pymongo import AsyncMongoClient

from beanie._odm import database_context as context
from beanie._odm.database_context import (
    Database,
    DatabaseRef,
    add_known_database,
    check_same_database,
    clear_database_state,
    collection_name_of,
    collection_of,
    database_to_remember,
    default_database,
    forget_known_databases,
    is_same_db,
    known_databases_of,
    resolve_database,
    restore_known_databases,
    works_in_database,
)
from beanie.exceptions import (
    CollectionNotInitializedError,
    DatabaseMismatchError,
    InitError,
)
from tests.support.database import server_dsn, unique_database_name

pytestmark = pytest.mark.unit


def _alternate_address_dsn() -> str:
    parts = urlsplit(server_dsn())
    host = parts.hostname or "127.0.0.1"
    other_port = (parts.port or 27017) + 1
    return urlunsplit(parts._replace(netloc=f"{host}:{other_port}"))


def _fake_model(
    database: Any = None, collection: Any = None, name: str | None = "things"
) -> Any:
    settings = SimpleNamespace(
        attached_database=database,
        attached_collection=collection,
        name=name,
    )
    return SimpleNamespace(
        beanie_model=SimpleNamespace(settings=settings), __name__="Thing"
    )


# ------------------------------------------------------- resolve_database


async def test_the_given_database_wins_over_everything(db):
    other = db.client[unique_database_name("unit_other")]
    async with Database(other):
        assert resolve_database(_fake_model(db), db) is db


async def test_the_block_database_wins_over_the_default(db):
    other = db.client[unique_database_name("unit_other")]
    async with Database(other):
        assert resolve_database(_fake_model(db)) is other


def test_without_a_block_the_default_database_is_used(db):
    assert resolve_database(_fake_model(db)) is db


def test_a_model_without_a_database_is_not_initialised():
    with pytest.raises(CollectionNotInitializedError) as raised:
        resolve_database(_fake_model(None))
    assert "Thing is not set up" in str(raised.value)
    assert "init_beanie" in raised.value.beanie_hint
    assert "Thing" in raised.value.beanie_hint


# ------------------------------------------------- database_to_remember


def test_without_a_block_the_default_database_is_remembered(db):
    assert database_to_remember(_fake_model(db)) is db


async def test_what_is_remembered_does_not_depend_on_an_earlier_block(db):
    before = database_to_remember(_fake_model(db))
    other = db.client[unique_database_name("unit_other")]
    async with Database(other):
        pass
    with context.bound_database(other):
        pass
    assert database_to_remember(_fake_model(db)) is before is db


async def test_the_block_database_is_remembered(db):
    other = db.client[unique_database_name("unit_other")]
    async with Database(other):
        assert database_to_remember(_fake_model(db)) is other


# ---------------------------------------------------------- collection_of


def test_the_collection_of_the_default_database_is_the_models(db):
    collection = db["things"]
    model = _fake_model(db, collection)
    assert collection_of(model) is collection


def test_a_model_without_a_collection_is_not_initialised(db):
    with pytest.raises(CollectionNotInitializedError) as raised_default:
        collection_of(_fake_model(db, None))
    assert "Thing is not set up" in str(raised_default.value)
    assert "init_beanie" in raised_default.value.beanie_hint
    with pytest.raises(CollectionNotInitializedError) as raised_explicit:
        collection_of(_fake_model(db, None), db)
    assert "Thing is not set up" in str(raised_explicit.value)
    assert "init_beanie" in raised_explicit.value.beanie_hint
    with pytest.raises(CollectionNotInitializedError) as raised_unattached:
        collection_of(_fake_model(None, None, name=None), db)
    assert "Thing is not set up" in str(raised_unattached.value)
    assert "init_beanie" in raised_unattached.value.beanie_hint


async def test_another_database_gets_the_collection_by_name(db):
    other = db.client[unique_database_name("unit_other")]
    model = _fake_model(db, db["things"], name="things")
    found = collection_of(model, other)
    assert found.database is other
    assert found.name == "things"
    assert collection_of(model, other) is found
    async with Database(other):
        assert collection_of(model).database is other


def test_another_database_needs_the_name_of_the_collection(db):
    other = db.client[unique_database_name("unit_other")]
    with pytest.raises(CollectionNotInitializedError) as raised:
        collection_of(_fake_model(db, db["things"], name=None), other)
    assert "Thing is not set up" in str(raised.value)
    assert "init_beanie" in raised.value.beanie_hint


# ------------------------------------------------------ check_same_database


def test_a_document_of_no_database_may_be_saved_anywhere(db):
    check_same_database(object(), None, db)


def test_a_document_may_be_saved_into_its_own_database(db):
    check_same_database(object(), db, db)


def test_the_same_database_through_another_object_is_accepted(db):
    again = db.client[db.name]
    assert again is not db
    check_same_database(object(), db, again)


def test_another_database_is_refused_and_named(db):
    other_name = unique_database_name("unit_other")
    other = db.client[other_name]

    class SampleItem:
        pass

    with pytest.raises(DatabaseMismatchError) as raised:
        check_same_database(SampleItem(), db, other)
    message = str(raised.value)
    assert "this SampleItem" in message
    assert f"'{db.name}'" in message
    assert f"'{other_name}'" in message
    assert "Database" in message
    assert "Build a new document" in raised.value.beanie_hint
    assert "leave the block" in raised.value.beanie_hint


async def test_the_same_name_on_another_client_is_refused(db):
    async with AsyncMongoClient(_alternate_address_dsn()) as stranger:
        with pytest.raises(DatabaseMismatchError) as raised:
            check_same_database(object(), db, stranger[db.name])
        assert f"'{db.name}'" in str(raised.value)
        assert "Build a new document" in raised.value.beanie_hint


# ------------------------------------------------------------- DatabaseRef


def test_a_copy_of_the_reference_is_the_same_reference(db):
    ref = DatabaseRef(db)
    assert copy.copy(ref) is ref
    assert copy.deepcopy(ref) is ref


def test_database_ref_is_transparent_to_equality_hash_and_pickle(db):
    other = db.client[unique_database_name("unit_other")]
    ref = DatabaseRef(db)
    assert ref == DatabaseRef(db)
    assert ref == DatabaseRef(other)
    empty = None
    assert ref == empty
    assert hash(ref) == hash(None)
    assert ref != db
    assert ref != 5
    assert pickle.loads(pickle.dumps(ref)) is None


# ------------------------------------------------------------ use_database


def test_use_database_needs_a_database():
    with pytest.raises(InitError, match="got int") as raised:
        Database(5)
    assert "AsyncDatabase" in str(raised.value)
    assert "AsyncDatabase" in raised.value.beanie_hint


async def test_blocks_nest_and_the_outer_database_comes_back(db):
    inner_db = db.client[unique_database_name("unit_inner")]
    assert context.current_database() is None
    async with Database(db):
        assert context.current_database() is db
        with Database(inner_db) as entered:
            assert entered.raw is inner_db
            assert context.current_database() is inner_db
        assert context.current_database() is db
    assert context.current_database() is None


def test_a_bound_block_ends_with_its_block(db):
    with context.bound_database(db):
        assert context.current_database() is db
    assert context.current_database() is None


# ------------------------------------------------------------------- adopt


class _Remembering:
    def __init__(self) -> None:
        self._loaded_from: DatabaseRef | None = None

    def remember_loaded_from(self, ref: DatabaseRef) -> None:
        self._loaded_from = ref


class _Forgetting:
    def __init__(self) -> None:
        self._loaded_from: Any = None


def test_adopt_marks_one_document_or_a_list(db):
    first, second, plain = _Remembering(), _Remembering(), _Forgetting()
    context.adopt(first, db)
    assert first._loaded_from is not None
    assert first._loaded_from.database is db
    context.adopt([second, plain], db)
    assert second._loaded_from is not None
    assert second._loaded_from.database is db
    assert plain._loaded_from is None


def test_adopt_without_a_database_does_nothing():
    item = _Remembering()
    context.adopt(item, None)
    assert item._loaded_from is None


# ------------------------------------------------------------------ bound_to


class _Writer:
    _loaded_from: DatabaseRef | None = None
    default: Any = None

    class _Group:
        def __get__(self, instance: Any, owner: Any) -> Any:
            return SimpleNamespace(
                settings=SimpleNamespace(attached_database=owner.default)
            )

    beanie_model = _Group()

    def __init__(self) -> None:
        self.seen: list[Any] = []

    def remember_loaded_from(self, ref: DatabaseRef) -> None:
        self._loaded_from = ref

    async def write(self, value: int) -> int:
        with context.bound_to(self) as database:
            self.seen.append(database)
            return value * 2


async def test_a_new_document_outside_any_block_has_no_default_to_remember():
    writer = _Writer()
    assert await writer.write(2) == 4
    assert writer._loaded_from is None
    assert writer.seen == [None]


async def test_a_new_document_outside_any_block_remembers_its_default(db):
    class DefaultedWriter(_Writer):
        default = db

    writer = DefaultedWriter()
    assert await writer.write(2) == 4
    assert writer._loaded_from is not None
    assert writer._loaded_from.database is db


async def test_a_new_document_remembers_the_database_of_the_block(db):
    writer = _Writer()
    async with Database(db):
        assert await writer.write(3) == 6
    assert writer._loaded_from is not None
    assert writer._loaded_from.database is db


async def test_a_loaded_document_is_written_to_its_own_database(db):
    writer = _Writer()
    writer._loaded_from = DatabaseRef(db)
    assert await writer.write(1) == 2
    assert writer.seen == [db]
    assert context.current_database() is None
    async with Database(db):
        await writer.write(1)
    assert writer.seen[-1] is db
    async with Database(db.client[db.name]):
        await writer.write(1)
    assert writer.seen[-1] == db


async def test_a_loaded_document_is_refused_in_a_block_of_another_database(db):
    other = db.client[unique_database_name("unit_other")]
    writer = _Writer()
    writer._loaded_from = DatabaseRef(db)
    async with Database(other):
        with pytest.raises(DatabaseMismatchError) as raised:
            await writer.write(1)
    assert f"'{db.name}'" in str(raised.value)
    assert f"'{other.name}'" in str(raised.value)
    assert "Build a new document" in raised.value.beanie_hint
    assert writer.seen == []


async def test_a_step_of_a_cascade_leaves_the_block_alone(db):
    other = db.client[unique_database_name("unit_other")]
    writer = _Writer()
    async with Database(db):
        with context.bound_to(writer, default=other) as database:
            assert database == other
            assert context.current_database() is db
    assert writer._loaded_from is not None
    assert writer._loaded_from.database is other


def test_bound_to_cascade_refuses_linked_document_bound_to_another_database(
    db,
):
    other = db.client[unique_database_name("unit_other")]
    writer = _Writer()
    writer._loaded_from = DatabaseRef(db)
    with (
        pytest.raises(DatabaseMismatchError) as raised,
        context.bound_to(writer, default=other),
    ):
        pass
    assert f"'{db.name}'" in str(raised.value)
    assert f"'{other.name}'" in str(raised.value)
    assert "Build a new document" in raised.value.beanie_hint


def test_bound_to_cascade_with_adopt_new_false_does_not_bind_document(db):
    other = db.client[unique_database_name("unit_other")]
    writer = _Writer()
    with context.bound_to(writer, default=other, adopt_new=False) as database:
        assert database is other
    assert writer._loaded_from is None


def test_bound_to_with_adopt_new_false_yields_none_and_does_not_bind(db):
    class DefaultedWriter(_Writer):
        default = db

    writer = DefaultedWriter()
    with context.bound_to(writer, adopt_new=False) as database:
        assert database is None
    assert writer._loaded_from is None


# ---------------- is_same_db, known databases, collection_name_of, default


def test_is_same_db_handles_none_arguments(db):
    assert is_same_db(None, None) is True
    assert is_same_db(db, None) is False
    assert is_same_db(None, db) is False
    assert is_same_db(db, db) is True


def test_default_database_and_collection_name_of(db):
    assert default_database(_fake_model(db)) is db
    assert default_database(_fake_model(None)) is None
    assert collection_name_of(_fake_model(db, name="items")) == "items"
    with pytest.raises(CollectionNotInitializedError) as raised:
        collection_name_of(_fake_model(db, name=None))
    assert "Thing is not set up" in str(raised.value)
    assert "init_beanie" in raised.value.beanie_hint


def test_known_databases_helpers_snapshot_restore_forget_and_clear(db):
    other = db.client[unique_database_name("unit_other")]

    class TrackedModel:
        pass

    class UntrackedModel:
        pass

    # Untracked model counts as working in any database
    assert works_in_database(UntrackedModel, db.name) is True
    assert known_databases_of([TrackedModel]) == {TrackedModel: (None, None)}

    add_known_database([TrackedModel], db)
    assert works_in_database(TrackedModel, db.name) is True
    assert works_in_database(TrackedModel, other.name) is False

    snapshot = known_databases_of([TrackedModel, UntrackedModel])
    assert snapshot[TrackedModel] == ({db}, {db.name: db})
    assert snapshot[UntrackedModel] == (None, None)

    add_known_database([TrackedModel, UntrackedModel], other)
    assert works_in_database(TrackedModel, other.name) is True
    assert works_in_database(UntrackedModel, db.name) is False

    restore_known_databases(snapshot)
    assert works_in_database(TrackedModel, other.name) is False
    assert works_in_database(UntrackedModel, db.name) is True

    forget_known_databases({TrackedModel})
    assert known_databases_of([TrackedModel]) == {TrackedModel: (None, None)}

    add_known_database([TrackedModel], db)
    with Database(db):
        clear_database_state()
        assert context.current_database() is None
    assert known_databases_of([TrackedModel]) == {TrackedModel: (None, None)}
