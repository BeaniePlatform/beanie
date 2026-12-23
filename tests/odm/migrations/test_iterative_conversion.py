"""Feature tests for @iterative_migration DB conversion, batching, shapes,
revisions, soft delete, and future string annotations."""

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from bson import Binary, ObjectId
from pydantic import ConfigDict, Field, ValidationError
from pymongo.asynchronous.collection import AsyncCollection
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._odm.database_context import bound_database
from beanie._odm.revision import revision_key_of
from beanie._odm.utils.init.orchestrator import Initializer
from beanie.exceptions import MigrationDefinitionError
from beanie.executors.migrate import MigrationSettings, run_migrate
from beanie.migrations import iterative_migration
from beanie.migrations._controllers._iterative import IterativeMigration
from tests.support.commands import CommandLog
from tests.support.database import (
    init,
    init_on,
    require_replica_set,
    scratch_database,
    server_dsn,
)

# Ignore nested-write deprecation warnings here: nested-write conversion tests
# verify legacy conversion behavior; deprecation warnings are tested in
# test_nested_output_deprecation.py.
pytestmark = [
    pytest.mark.feature,
    pytest.mark.filterwarnings(
        "ignore:writing into the nested name:DeprecationWarning"
    ),
]

ONE = ObjectId("000000000000000000000001")
TWO = ObjectId("000000000000000000000002")


class LegacyNote(Document):
    label: str

    class Settings:
        name = "notes"


class MigratedNote(Document):
    title: str

    class Settings:
        name = "notes"


class LegacyProfile(Document):
    name: str = ""
    data: dict[str, Any] = {}
    address: dict[str, Any] = {}
    tags: list[str] = []
    note: Any = None

    class Settings:
        name = "profiles"


class MigratedProfile(Document):
    name: str = ""
    data: dict[str, Any] = {}
    address: dict[str, Any] = {}
    tags: list[str] = []
    note: Any = None
    level: int = 7

    class Settings:
        name = "profiles"


class OpenProfile(Document):
    name: str = ""

    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "profiles"


class LegacyAliased(Document):
    model_config = ConfigDict(populate_by_name=True)
    full_name: str = Field(alias="n")

    class Settings:
        name = "aliased_records"


class MigratedAliased(Document):
    model_config = ConfigDict(populate_by_name=True)
    full_name: str = Field(alias="n")
    tag: str = ""

    class Settings:
        name = "aliased_records"


class LegacyRevised(Document):
    name: str = ""

    class Settings:
        name = "revised_records"
        use_revision = True


class MigratedRevised(Document):
    name: str = ""
    extra: str = ""

    class Settings:
        name = "revised_records"
        use_revision = True


class LegacySoft(Document):
    name: str = ""

    class Settings:
        name = "soft_records"
        use_soft_delete = True


class MigratedSoft(Document):
    name: str = ""
    extra: str = ""

    class Settings:
        name = "soft_records"
        use_soft_delete = True


class LateSoft(Document):
    name: str = ""
    extra: str = ""

    class Settings:
        name = "late_soft_records"
        use_soft_delete = True


async def _relabel(
    input_document: LegacyNote, output_document: MigratedNote
) -> None:
    await asyncio.sleep(0)
    output_document.title = input_document.label


async def _init_shared(
    database: AsyncDatabase[Any], *models: type[Document]
) -> None:
    """Initialize models sharing one collection, as MigrationNode does."""
    initializer = Initializer(
        database=database,
        document_models=list(models),
        shared_collections=True,
    )
    with bound_database(initializer.database):
        await initializer


async def _run_controller(
    database: AsyncDatabase[Any],
    controller: IterativeMigration,
    *,
    session: Any = None,
) -> None:
    await _init_shared(database, *controller.models)
    with bound_database(database):
        await controller.run(session=session)


async def _fill_notes(collection: AsyncCollection[Any], count: int) -> None:
    if count:
        await collection.insert_many({"label": f"n{i}"} for i in range(count))


async def _convert_profile(
    function: Any, raw: dict[str, Any]
) -> dict[str, Any]:
    async with scratch_database("it_shape") as database:
        collection = database["profiles"]
        await collection.insert_one(raw)
        await _run_controller(database, iterative_migration()(function))
        row = await collection.find_one({"_id": raw["_id"]})
        assert row is not None
        return row


# ----------------------------------------------------------------- running


async def test_empty_collection_stays_empty_and_writes_nothing() -> None:
    log = CommandLog()
    async with scratch_database("it_empty", listeners=[log]) as database:
        collection = database["notes"]
        controller = iterative_migration(batch_size=3)(_relabel)
        await _init_shared(database, *controller.models)
        log.clear()
        with bound_database(database):
            await controller.run(session=None)
        update_commands = [
            cmd for cmd in log.commands if cmd.get("update") == "notes"
        ]
        assert update_commands == []
        assert await collection.count_documents({}) == 0


async def test_every_document_is_converted_with_same_id() -> None:
    async with scratch_database("it_same_id") as database:
        collection = database["notes"]
        await _fill_notes(collection, 7)
        before = [doc["_id"] async for doc in collection.find({}).sort("_id")]
        await _run_controller(
            database, iterative_migration(batch_size=3)(_relabel)
        )
        docs = [doc async for doc in collection.find({}).sort("_id")]
        assert [doc["_id"] for doc in docs] == before
        assert [doc["title"] for doc in docs] == [f"n{i}" for i in range(7)]
        assert all("label" not in doc for doc in docs)


@pytest.mark.parametrize(
    "count, size, written_before, expected_batches",
    [
        (7, 3, [0, 0, 0, 3, 3, 3, 6], [3, 3, 1]),
        (6, 3, [0, 0, 0, 3, 3, 3], [3, 3]),
        (4, 10, [0, 0, 0, 0], [4]),
        (3, 1, [0, 1, 2], [1, 1, 1]),
    ],
)
async def test_documents_are_written_in_groups_of_batch_size(
    count: int,
    size: int,
    written_before: list[int],
    expected_batches: list[int],
) -> None:
    log = CommandLog()
    async with scratch_database("it_batch", listeners=[log]) as database:
        collection = database["notes"]
        await _fill_notes(collection, count)
        seen: list[int] = []

        async def spy(
            input_document: LegacyNote, output_document: MigratedNote
        ) -> None:
            seen.append(
                await collection.count_documents({"title": {"$exists": True}})
            )
            output_document.title = input_document.label

        controller = iterative_migration(batch_size=size)(spy)
        await _init_shared(database, *controller.models)
        log.clear()
        with bound_database(database):
            await controller.run(session=None)

        update_sizes = [
            len(cmd["updates"])
            for cmd in log.commands
            if cmd.get("update") == "notes"
        ]
        assert seen == written_before
        assert update_sizes == expected_batches
        assert (
            await collection.count_documents({"title": {"$exists": True}})
            == count
        )


async def test_function_gets_the_stored_document_as_input_class() -> None:
    async with scratch_database("it_input_cls") as database:
        await _fill_notes(database["notes"], 2)
        seen: list[Any] = []

        async def spy(
            input_document: LegacyNote, output_document: MigratedNote
        ) -> None:
            await asyncio.sleep(0)
            seen.append(input_document)
            output_document.title = "t"

        await _run_controller(database, iterative_migration()(spy))
        assert all(type(item) is LegacyNote for item in seen)
        assert sorted(item.label for item in seen) == ["n0", "n1"]


async def test_function_with_self_gets_none_for_self() -> None:
    async with scratch_database("it_self_none") as database:
        await _fill_notes(database["notes"], 1)
        selves: list[Any] = []

        class Holder:
            @iterative_migration()
            async def go(
                self, input_document: LegacyNote, output_document: MigratedNote
            ) -> None:
                await asyncio.sleep(0)
                selves.append(self)
                output_document.title = "t"

        await _run_controller(database, Holder.go)
        assert selves == [None]


async def test_error_of_the_function_reaches_the_caller_after_earlier_batches() -> (
    None
):
    async with scratch_database("it_err_batch") as database:
        collection = database["notes"]
        await _fill_notes(collection, 5)
        calls = 0

        async def failing(
            input_document: LegacyNote, output_document: MigratedNote
        ) -> None:
            await asyncio.sleep(0)
            nonlocal calls
            calls += 1
            if calls == 3:
                raise KeyError("stop")
            output_document.title = input_document.label

        with pytest.raises(KeyError, match="stop"):
            await _run_controller(
                database, iterative_migration(batch_size=2)(failing)
            )
        done = await collection.count_documents({"title": {"$exists": True}})
        assert done == 2


async def test_value_that_does_not_fit_the_output_class_gives_pydantic_error() -> (
    None
):
    async with scratch_database("it_pydantic_err") as database:
        await _fill_notes(database["notes"], 1)

        async def bad(
            input_document: LegacyNote, output_document: MigratedNote
        ) -> None:
            await asyncio.sleep(0)
            output_document.title = [1, 2]

        with pytest.raises(ValidationError, match="title") as caught:
            await _run_controller(database, iterative_migration()(bad))
        errors = caught.value.errors()
        assert errors[0]["loc"] == ("title",)
        assert "string" in errors[0]["type"]


@pytest.mark.replica_set
async def test_session_is_used_for_reads_and_writes() -> None:
    async with scratch_database("it_session") as database:
        await require_replica_set(database.client)
        collection = database["notes"]
        await _fill_notes(collection, 4)
        controller = iterative_migration(batch_size=2)(_relabel)
        await _init_shared(database, *controller.models)

        async with database.client.start_session() as session:
            await session.start_transaction()
            with bound_database(database):
                await controller.run(session=session)
            await session.abort_transaction()
        assert (
            await collection.count_documents({"title": {"$exists": True}}) == 0
        )

        async with database.client.start_session() as session:
            await session.start_transaction()
            with bound_database(database):
                await controller.run(session=session)
            await session.commit_transaction()
        assert (
            await collection.count_documents({"title": {"$exists": True}}) == 4
        )


# ---------------------------------------------------- how the new one is made


async def test_nothing_assigned_keeps_the_values_of_the_input() -> None:
    async def keep(
        input_document: LegacyProfile, output_document: MigratedProfile
    ) -> None:
        await asyncio.sleep(0)

    raw = {"_id": ONE, "name": "a", "tags": ["x"], "address": {"city": "c"}}
    row = await _convert_profile(keep, raw)
    assert row["name"] == "a"
    assert row["tags"] == ["x"]
    assert row["address"] == {"city": "c"}


@pytest.mark.parametrize(
    "value", ["text", 5, ["a", "b"], None, {"key": "val"}], ids=repr
)
async def test_assigned_values_are_in_the_new_document(value: Any) -> None:
    async def assign(
        input_document: LegacyProfile, output_document: MigratedProfile
    ) -> None:
        await asyncio.sleep(0)
        output_document.note = value

    row = await _convert_profile(assign, {"_id": ONE, "name": "a"})
    assert row["note"] == value


async def test_new_field_of_the_output_class_gets_its_default() -> None:
    async def keep(
        input_document: LegacyProfile, output_document: MigratedProfile
    ) -> None:
        await asyncio.sleep(0)

    row = await _convert_profile(keep, {"_id": ONE, "name": "a"})
    assert row["level"] == 7


async def test_assigned_dict_replaces_the_old_value() -> None:
    async def assign(
        input_document: LegacyProfile, output_document: MigratedProfile
    ) -> None:
        await asyncio.sleep(0)
        output_document.data = {"new": 1}

    row = await _convert_profile(
        assign, {"_id": ONE, "data": {"old": 1, "extra": 2}}
    )
    assert row["data"] == {"new": 1}


async def test_assigned_empty_dict_clears_the_value() -> None:
    async def clear(
        input_document: LegacyProfile, output_document: MigratedProfile
    ) -> None:
        await asyncio.sleep(0)
        output_document.data = {}

    row = await _convert_profile(clear, {"_id": ONE, "data": {"old": 1}})
    assert row["data"] == {}


async def test_assigned_list_replaces_the_old_list() -> None:
    async def assign(
        input_document: LegacyProfile, output_document: MigratedProfile
    ) -> None:
        await asyncio.sleep(0)
        output_document.tags = ["z"]

    row = await _convert_profile(assign, {"_id": ONE, "tags": ["a", "b"]})
    assert row["tags"] == ["z"]


async def test_nested_assignment_changes_only_that_key() -> None:
    async def nested(
        input_document: LegacyProfile, output_document: MigratedProfile
    ) -> None:
        await asyncio.sleep(0)
        output_document.address.city = "x"

    raw = {
        "_id": ONE,
        "address": {"city": "c", "postal": "9", "deep": {"code": 1}},
    }
    row = await _convert_profile(nested, raw)
    assert row["address"] == {"city": "x", "postal": "9", "deep": {"code": 1}}


async def test_nested_assignment_two_levels_deep() -> None:
    async def nested(
        input_document: LegacyProfile, output_document: MigratedProfile
    ) -> None:
        await asyncio.sleep(0)
        output_document.address.deep.zone = 2

    raw = {"_id": ONE, "address": {"deep": {"code": 1}, "city": "c"}}
    row = await _convert_profile(nested, raw)
    assert row["address"] == {"deep": {"code": 1, "zone": 2}, "city": "c"}


async def test_nested_assignment_where_the_input_has_no_such_value() -> None:
    async def nested(
        input_document: LegacyProfile, output_document: MigratedProfile
    ) -> None:
        await asyncio.sleep(0)
        output_document.address.city = "x"

    row = await _convert_profile(nested, {"_id": ONE, "name": "a"})
    assert row["address"] == {"city": "x"}


async def test_reading_an_unassigned_nested_name_changes_nothing() -> None:
    async def read_only(
        input_document: LegacyProfile, output_document: MigratedProfile
    ) -> None:
        await asyncio.sleep(0)
        _ = output_document.address.city

    raw = {"_id": ONE, "address": {"city": "c", "postal": "9"}}
    row = await _convert_profile(read_only, raw)
    assert row["address"] == {"city": "c", "postal": "9"}


async def test_reading_an_unassigned_top_level_field_changes_nothing() -> None:
    async def read_only(
        input_document: LegacyProfile, output_document: MigratedProfile
    ) -> None:
        await asyncio.sleep(0)
        _ = output_document.name

    row = await _convert_profile(read_only, {"_id": ONE, "name": "keep"})
    assert row["name"] == "keep"


async def test_reading_an_assigned_name_gives_the_assigned_value() -> None:
    seen: list[tuple[Any, Any]] = []

    async def read_back(
        input_document: LegacyProfile, output_document: MigratedProfile
    ) -> None:
        await asyncio.sleep(0)
        output_document.name = "new"
        output_document.address.city = "x"
        seen.append((output_document.name, output_document.address.city))

    await _convert_profile(read_back, {"_id": ONE, "name": "old"})
    assert seen == [("new", "x")]


async def test_field_stored_but_listed_by_no_class_is_dropped() -> None:
    async def keep(
        input_document: LegacyProfile, output_document: MigratedProfile
    ) -> None:
        await asyncio.sleep(0)

    row = await _convert_profile(
        keep, {"_id": ONE, "name": "a", "ghost": "boo"}
    )
    assert "ghost" not in row
    assert row["name"] == "a"


async def test_assigning_an_unknown_field_on_default_output_is_refused() -> (
    None
):
    async def extra(
        input_document: LegacyProfile, output_document: MigratedProfile
    ) -> None:
        await asyncio.sleep(0)
        output_document.unknown_field = "u"

    with pytest.raises(MigrationDefinitionError, match="unknown_field") as exc:
        await _convert_profile(extra, {"_id": ONE, "name": "a"})
    assert "MigratedProfile" in str(exc.value)
    assert exc.value.beanie_hint is not None
    assert "output model" in exc.value.beanie_hint


async def test_assigning_an_extra_field_on_extra_allow_output_is_stored() -> (
    None
):
    async def extra(
        input_document: LegacyProfile, output_document: OpenProfile
    ) -> None:
        await asyncio.sleep(0)
        output_document.custom_flag = "yes"

    row = await _convert_profile(extra, {"_id": ONE, "name": "a"})
    assert row["custom_flag"] == "yes"
    assert row["name"] == "a"


async def test_stored_key_stays_the_alias_of_the_output_class() -> None:
    async def add_tag(
        input_document: LegacyAliased, output_document: MigratedAliased
    ) -> None:
        await asyncio.sleep(0)
        output_document.tag = "z"

    async with scratch_database("it_alias") as database:
        collection = database["aliased_records"]
        await collection.insert_one({"_id": ONE, "n": "a"})
        await _run_controller(database, iterative_migration()(add_tag))
        assert await collection.find_one({"_id": ONE}) == {
            "_id": ONE,
            "n": "a",
            "tag": "z",
        }


async def test_string_annotations_work_in_migration_file(
    tmp_path: Path,
) -> None:
    script = """
from __future__ import annotations

from beanie import Document
from beanie.migrations import iterative_migration


class OldStringNote(Document):
    name: str

    class Settings:
        name = "string_notes"


class StringNote(Document):
    name: str
    title: str

    class Settings:
        name = "string_notes"


class Forward:
    @iterative_migration()
    async def name_to_title(
        self, input_document: OldStringNote, output_document: StringNote
    ) -> None:
        output_document.title = input_document.name
"""
    (tmp_path / "20240101000000_strings.py").write_text(script)
    async with scratch_database("it_future_ann") as database:
        collection = database["string_notes"]
        await collection.insert_many([{"name": str(i)} for i in range(3)])
        await run_migrate(
            MigrationSettings(
                connection_string=server_dsn(),
                database=database.name,
                out=str(tmp_path),
                use_transaction=False,
            )
        )
        titles = {doc["title"] async for doc in collection.find({})}
        assert titles == {"0", "1", "2"}


# ------------------------------------------------ revisions and soft delete


async def test_revision_class_rows_are_written_with_a_new_revision() -> None:
    async def add_extra(
        input_document: LegacyRevised, output_document: MigratedRevised
    ) -> None:
        await asyncio.sleep(0)
        output_document.extra = "e"

    async with scratch_database("it_rev") as database:
        collection = database["revised_records"]
        rev_key = revision_key_of(LegacyRevised)
        initial_rev = Binary.from_uuid(uuid4())
        await collection.insert_many(
            [
                {"_id": ONE, "name": "a", rev_key: initial_rev},
                {"_id": TWO, "name": "b"},
            ]
        )
        await _run_controller(database, iterative_migration()(add_extra))
        rows = [doc async for doc in collection.find({}).sort("_id")]
        assert [row["extra"] for row in rows] == ["e", "e"]
        assert rows[0][rev_key] is not None
        assert rows[0][rev_key] != initial_rev
        assert rows[1][rev_key] is not None


async def test_live_and_deleted_rows_are_migrated_and_stay_as_they_were() -> (
    None
):
    async def add_extra(
        input_document: LegacySoft, output_document: MigratedSoft
    ) -> None:
        await asyncio.sleep(0)
        output_document.extra = "e"

    async with scratch_database("it_soft") as database:
        collection = database["soft_records"]
        stamp = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
        await collection.insert_many(
            [
                {"_id": ONE, "name": "live", "_deleted_at": None},
                {"_id": TWO, "name": "gone", "_deleted_at": stamp},
            ]
        )
        await _run_controller(database, iterative_migration()(add_extra))
        live = await collection.find_one({"_id": ONE})
        gone = await collection.find_one({"_id": TWO})
        assert live is not None
        assert gone is not None
        assert live["extra"] == "e"
        assert live["_deleted_at"] is None
        assert gone["extra"] == "e"
        assert gone["_deleted_at"] == stamp.replace(tzinfo=None)

        await init_on(database, MigratedSoft)
        assert await MigratedSoft.get(TWO) is None
        assert [doc.id async for doc in MigratedSoft.find_all()] == [ONE]


async def test_restore_after_migration_brings_back_the_new_shape() -> None:
    async def add_extra(
        input_document: LegacySoft, output_document: MigratedSoft
    ) -> None:
        await asyncio.sleep(0)
        output_document.extra = "e"

    async with scratch_database("it_soft_restore") as database:
        collection = database["soft_records"]
        await collection.insert_one(
            {"_id": ONE, "name": "gone", "_deleted_at": datetime.now(UTC)}
        )
        await _run_controller(database, iterative_migration()(add_extra))

        await init_on(database, MigratedSoft)
        row = await MigratedSoft.find_one({"_id": ONE}, with_deleted=True)
        assert row is not None
        await row.restore()
        restored = await MigratedSoft.get(ONE)
        assert restored is not None
        assert restored.extra == "e"


async def test_soft_deleted_rows_are_migrated_when_the_file_is_imported_first() -> (
    None
):
    async def add_extra(
        input_document: LateSoft, output_document: LateSoft
    ) -> None:
        await asyncio.sleep(0)
        output_document.extra = "e"

    # Controller is created before LateSoft is initialized; soft delete flag
    # must be read at run time, not at decoration time.
    migration = iterative_migration()(add_extra)
    stamp = datetime(2026, 2, 3, 4, 5, 6, tzinfo=UTC)
    async with init(LateSoft):
        collection = LateSoft.get_pymongo_collection()
        await collection.insert_many(
            [
                {"_id": ONE, "name": "live", "_deleted_at": None},
                {"_id": TWO, "name": "gone", "_deleted_at": stamp},
            ]
        )
        await migration.run(session=None)
        live = await collection.find_one({"_id": ONE})
        gone = await collection.find_one({"_id": TWO})
        assert live is not None
        assert gone is not None
        assert live["extra"] == "e"
        assert gone["extra"] == "e"
        assert gone["_deleted_at"] == stamp.replace(tzinfo=None)
