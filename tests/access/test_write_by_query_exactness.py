"""A write of the data service names exactly the rows it changes, refuses what
the model cannot hold, and takes its soft delete from the models alone."""

from __future__ import annotations

from typing import Any

import pytest
from bson import DBRef, Int64
from pydantic import ConfigDict
from pymongo import AsyncMongoClient

from beanie import Document
from beanie._modes import Mode
from beanie.exceptions import AccessError, ExternalError, PolicyError
from beanie.fields import Link
from beanie.platform.access._journal import Journal, journal_collection
from beanie.platform.access._policy import Policy
from beanie.platform.access._service import DataService
from tests.support.commands import CommandLog
from tests.support.database import (
    init_on,
    scratch_database,
    server_dsn,
    unique_database_name,
)
from tests.support.failpoint import failpoint, unique_app_name

pytestmark = pytest.mark.feature

SERVICE = "_beanie_admin"


class Cached(Document):
    label: str
    qty: int = 0

    class Settings:
        name = "wbqx_cached"
        use_cache = True


class Strict(Document):
    n: int = 0

    class Settings:
        name = "wbqx_strict"


class Loose(Document):
    model_config = ConfigDict(extra="allow")
    n: int = 0

    class Settings:
        name = "wbqx_loose"


class Keeper(Document):
    name: str = ""

    class Settings:
        name = "wbqx_keeper"


class Pet(Document):
    name: str = ""
    keeper: Link[Keeper] | None = None

    class Settings:
        name = "wbqx_pet"


class Trash(Document):
    label: str = ""

    class Settings:
        name = "wbqx_trash"
        use_soft_delete = True


ALL = (Cached, Strict, Loose, Keeper, Pet, Trash)
MODELS: dict[str, type[Document]] = {
    "wbqx_cached": Cached,
    "wbqx_strict": Strict,
    "wbqx_loose": Loose,
    "wbqx_keeper": Keeper,
    "wbqx_pet": Pet,
    "wbqx_trash": Trash,
}


def _service(db: Any, **options: Any) -> DataService:
    return DataService(
        db,
        Policy(mode=Mode.FULL, **options),
        models=MODELS,
        journal=Journal(db),
    )


async def test_the_ids_and_the_count_are_read_from_the_database_not_the_cache() -> (
    None
):
    async with scratch_database("wbqx_cache") as db:
        await init_on(db, *ALL)
        service = _service(db)
        old = await Cached(label="x").insert()
        assert await Cached.find({"label": "x"}).count() == 1
        first = await service.update(
            "wbqx_cached", {"label": "x"}, {"$set": {"qty": 1}}, dry_run=True
        )
        assert first.ids == [old.id]
        await db["wbqx_cached"].delete_one({"_id": old.id})
        fresh = await db["wbqx_cached"].insert_one({"label": "x", "qty": 0})
        again = await service.update(
            "wbqx_cached", {"label": "x"}, {"$set": {"qty": 1}}
        )
        assert again.ids == [fresh.inserted_id]
        assert again.affected == 1
        (entry,) = [
            r
            async for r in db[journal_collection(SERVICE)].find(
                {"security": False}
            )
        ]
        assert entry["doc_ids"] == [fresh.inserted_id]


async def test_an_undeclared_field_is_refused_and_named() -> None:
    async with scratch_database("wbqx_undeclared") as db:
        await init_on(db, *ALL)
        service = _service(db)
        with pytest.raises(
            PolicyError, match="undeclared fields: x"
        ) as caught:
            await service.insert("wbqx_strict", [{"n": 1, "x": 2}])
        assert caught.value.beanie_hint
        assert await db["wbqx_strict"].count_documents({}) == 0
        await service.insert("wbqx_loose", [{"n": 1, "x": 2}])
        row = await db["wbqx_loose"].find_one({})
        assert row is not None
        assert row["x"] == 2


async def test_a_long_number_is_stored_as_the_model_holds_it() -> None:
    async with scratch_database("wbqx_long") as db:
        await init_on(db, *ALL)
        await _service(db).insert("wbqx_strict", [{"n": {"$numberLong": "5"}}])
        row = await db["wbqx_strict"].find_one({})
        assert row is not None
        assert row["n"] == 5
        assert type(row["n"]) is int
        assert type(row["n"]) is not Int64


async def test_the_models_alone_decide_the_soft_delete() -> None:
    async with scratch_database("wbqx_soft") as db:
        await init_on(db, *ALL)
        service = _service(db)
        await Trash(label="t").insert()
        with pytest.raises(PolicyError, match="allow_hard_delete"):
            await service.delete("wbqx_trash", {"label": "t"}, hard=True)
        marked = await service.delete("wbqx_trash", {"label": "t"})
        assert marked.affected == 1
        row = await db["wbqx_trash"].find_one({"label": "t"})
        assert row is not None
        assert row["_deleted_at"] is not None
        back = await service.restore("wbqx_trash", {"label": "t"})
        assert back.affected == 1
        assert (await service.count("wbqx_trash", {})) == 1


async def test_an_insert_that_the_database_refuses_closes_its_entry_as_failed() -> (
    None
):
    name = unique_database_name("wbqx_fail")
    client: AsyncMongoClient[Any]
    async with AsyncMongoClient(
        server_dsn(), appName=unique_app_name()
    ) as client:
        db = client[name]
        try:
            await init_on(db, *ALL)
            service = _service(db)
            async with failpoint(
                client,
                mode={"skip": 1},
                data={"failCommands": ["insert"], "errorCode": 2},
            ):
                with pytest.raises(ExternalError):
                    await service.insert("wbqx_strict", [{"n": 1}])
            (entry,) = [
                r
                async for r in db[journal_collection(SERVICE)].find(
                    {"security": False}
                )
            ]
            assert entry["status"] == "failed"
            assert entry["affected"] == 0
            assert not entry["doc_ids"]
            assert await db["wbqx_strict"].count_documents({}) == 0
        finally:
            await client.drop_database(name)


async def test_a_duplicate_id_insert_records_what_was_written() -> None:
    async with scratch_database("wbqx_dupe") as db:
        await init_on(db, *ALL)
        service = _service(db)
        keep = await Keeper(name="k").insert()
        with pytest.raises(ExternalError):
            await service.insert(
                "wbqx_keeper",
                [
                    {"name": "a"},
                    {"_id": {"$oid": str(keep.id)}, "name": "b"},
                    {"name": "c"},
                ],
            )
        (entry,) = [
            r
            async for r in db[journal_collection(SERVICE)].find(
                {"security": False}
            )
        ]
        assert entry["status"] == "failed"
        assert entry["affected"] == 1
        assert len(entry["doc_ids"]) == 1


async def test_a_filter_on_a_linked_document_is_counted_and_written() -> None:
    async with scratch_database("wbqx_link") as db:
        await init_on(db, *ALL)
        service = _service(db)
        keeper = await Keeper(name="ann").insert()
        await db["wbqx_pet"].insert_one(
            {"name": "rex", "keeper": DBRef("wbqx_keeper", keeper.id)}
        )
        done = await service.update(
            "wbqx_pet",
            {"keeper.$id": {"$oid": str(keeper.id)}},
            {"$set": {"name": "max"}},
        )
        assert (done.matched, done.affected) == (1, 1)


async def test_a_bounded_policy_does_not_count_the_whole_collection() -> None:
    log = CommandLog()
    async with scratch_database("wbqx_count", listeners=[log]) as db:
        await init_on(db, *ALL)
        service = _service(db, max_affected=5)
        await db["wbqx_strict"].insert_many([{"n": i} for i in range(50)])
        log.clear()
        with pytest.raises(PolicyError, match="more than 5"):
            await service.update(
                "wbqx_strict",
                {"n": {"$gte": 0}},
                {"$set": {"n": 1}},
                many=True,
            )
        counting = [
            cmd["pipeline"]
            for name, cmd in zip(log.names, log.commands, strict=True)
            if name == "aggregate"
            and any("$match" in stage for stage in cmd["pipeline"])
        ]
        assert counting
        assert all({"$limit": 6} in pipeline for pipeline in counting)


async def test_a_service_on_another_database_says_what_to_do() -> None:
    async with (
        scratch_database("wbqx_home") as home,
        scratch_database("wbqx_other") as other,
    ):
        await init_on(home, *ALL)
        await other["wbqx_strict"].insert_one({"n": 1})
        service = _service(other)
        with pytest.raises(AccessError) as caught:
            await service.update("wbqx_strict", {"n": 1}, {"$set": {"n": 2}})
        assert caught.value.beanie_hint
        assert "internal error" not in str(caught.value)


async def test_an_empty_filter_is_refused_unless_the_policy_allows_it() -> (
    None
):
    async with scratch_database("wbqx_empty") as db:
        await init_on(db, *ALL)
        service = _service(db)
        await db["wbqx_strict"].insert_many([{"n": 1}, {"n": 2}])
        with pytest.raises(PolicyError, match="empty filter") as caught:
            await service.update(
                "wbqx_strict", {}, {"$set": {"n": 3}}, many=True
            )
        assert caught.value.beanie_hint
        open_service = _service(db, allow_unbounded_write=True)
        done = await open_service.update(
            "wbqx_strict", {}, {"$set": {"n": 3}}, many=True
        )
        assert done.affected == 2


async def test_an_insert_dry_run_counts_and_a_real_insert_records_its_ids() -> (
    None
):
    async with scratch_database("wbqx_insert") as db:
        await init_on(db, *ALL)
        service = _service(db)
        dry = await service.insert(
            "wbqx_strict", [{"n": 1}, {"n": 2}], dry_run=True
        )
        assert dry.dry_run is True
        assert dry.matched == 2
        assert await db["wbqx_strict"].count_documents({}) == 0
        done = await service.insert("wbqx_strict", [{"n": 1}, {"n": 2}])
        assert done.dry_run is False
        assert done.affected == 2
        (entry,) = [
            r
            async for r in db[journal_collection(SERVICE)].find(
                {"security": False}
            )
        ]
        assert entry["affected"] == 2
        assert len(entry["doc_ids"]) == 2
