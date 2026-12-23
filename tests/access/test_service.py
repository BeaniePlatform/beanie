"""Tests for `DataService`: reads, writes, limits, shaping, errors, and audit.

Reads are limited, shaped, and bounded. Writes are checked against mode,
database user privileges, validators, and affected-document bounds before
anything happens. Every call, allowed or refused, is audited without leaking
document values or driver internals.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import pymongo.errors as pymongo_errors
import pytest
from bson import ObjectId
from pymongo import AsyncMongoClient
from pymongo.asynchronous.collection import AsyncCollection
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import OperationFailure, ServerSelectionTimeoutError

from beanie import Document
from beanie._codec.ejson import to_ejson
from beanie._modes import Mode
from beanie._odm.privileges import Privileges
from beanie._odm.queries.pipeline import PipelineBuilder
from beanie._rights import Right
from beanie._rights_patterns import Name
from beanie.exceptions import (
    AccessError,
    ExpectedCountError,
    ExternalError,
    PolicyError,
)
from beanie.platform.access._audit import AuditEvent, MemoryAudit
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


def _people_docs(count: int = 10) -> list[dict[str, Any]]:
    return [
        {"n": i, "name": f"user{i}", "tag": "even" if i % 2 == 0 else "odd"}
        for i in range(count)
    ]


class Person(Document):
    n: int = 0
    name: str = ""
    tag: str = ""

    class Settings:
        name = "people"


class Fresh(Document):
    id: int
    n: int = 0

    class Settings:
        name = "fresh"


class Order(Document):
    n: int = 0
    memo: str = ""

    class Settings:
        name = "orders"


class Thing(Document):
    n: int = 0

    class Settings:
        name = "things"


class Many(Document):
    n: int = 0

    class Settings:
        name = "many"


class Note(Document):
    title: str = ""
    secret: str = ""

    class Settings:
        name = "notes"


class Blob(Document):
    payload: str = ""

    class Settings:
        name = "blobs"


class ManyNote(Document):
    text: str = ""

    class Settings:
        name = "many_notes"


class LinkRow(Document):
    to: int = 0

    class Settings:
        name = "links"


class Row(Document):
    n: int = 0

    class Settings:
        name = "rows"


class Key(Document):
    id: str

    class Settings:
        name = "keys"


class Doc(Document):
    n: int = 0
    tenant: str = ""

    class Settings:
        name = "docs"


class Client(Document):
    n: int = 0
    name: str = ""

    class Settings:
        name = "clients"


MODELS: dict[str, type[Document]] = {
    "docs": Doc,
    "clients": Client,
    "people": Person,
    "fresh": Fresh,
    "orders": Order,
    "things": Thing,
    "many": Many,
    "notes": Note,
    "keys": Key,
    "blobs": Blob,
    "many_notes": ManyNote,
    "links": LinkRow,
    "rows": Row,
}


@pytest.fixture
async def people_env() -> AsyncIterator[
    tuple[AsyncDatabase[Any], AsyncCollection[Any]]
]:
    async with scratch_database("acc_svc") as db:
        await init_on(db, *MODELS.values())
        collection = db["people"]
        await collection.insert_many(_people_docs(10))
        yield db, collection


def _make(
    db: AsyncDatabase[Any], mode: Mode = Mode.READ_ONLY, **options: Any
) -> tuple[DataService, MemoryAudit]:
    audit = options.pop("audit", MemoryAudit())
    privileges = options.pop("privileges", None)
    policy = Policy(mode=mode, **options)
    return (
        DataService(
            db,
            policy,
            privileges=privileges,
            audit=audit,
            models=MODELS,
        ),
        audit,
    )


# ------------------------------------------------------------------- reads


async def test_find_returns_a_page(
    people_env: tuple[AsyncDatabase[Any], AsyncCollection[Any]],
) -> None:
    db, _ = people_env
    service, _ = _make(db)
    page = await service.find("people", {"tag": "even"}, sort={"n": 1})
    assert [d["n"] for d in page.documents] == [0, 2, 4, 6, 8]
    assert not page.truncated


async def test_find_uses_default_limit_and_reports_truncation(
    people_env: tuple[AsyncDatabase[Any], AsyncCollection[Any]],
) -> None:
    db, _ = people_env
    service, _ = _make(db, default_limit=3)
    page = await service.find("people", sort={"n": 1})
    assert len(page.documents) == 3
    assert page.truncated
    assert page.limit == 3


async def test_large_limit_is_reduced_with_note(
    people_env: tuple[AsyncDatabase[Any], AsyncCollection[Any]],
) -> None:
    db, _ = people_env
    service, _ = _make(db, max_limit=4, default_limit=2)
    page = await service.find("people", limit=100)
    assert len(page.documents) == 4
    assert any("reduced" in note for note in page.notes)


async def test_skip_and_projection(
    people_env: tuple[AsyncDatabase[Any], AsyncCollection[Any]],
) -> None:
    db, _ = people_env
    service, _ = _make(db)
    page = await service.find(
        "people", sort={"n": 1}, skip=8, projection={"n": 1, "_id": 0}
    )
    assert page.documents == [{"n": 8}, {"n": 9}]


async def test_skip_has_ceiling(
    people_env: tuple[AsyncDatabase[Any], AsyncCollection[Any]],
) -> None:
    db, _ = people_env
    service, _ = _make(db, max_skip=5)
    with pytest.raises(PolicyError, match="skip") as caught:
        await service.find("people", skip=6)
    assert caught.value.beanie_hint


async def test_string_ids_find_documents_when_schema_says_objectid(
    people_env: tuple[AsyncDatabase[Any], AsyncCollection[Any]],
) -> None:
    db, people = people_env
    service, _ = _make(db)
    one = await people.find_one({"n": 3})
    assert one is not None
    page = await service.find("people", {"_id": str(one["_id"])})
    assert [d["n"] for d in page.documents] == [3]


async def test_extended_json_filters_work(
    people_env: tuple[AsyncDatabase[Any], AsyncCollection[Any]],
) -> None:
    db, people = people_env
    service, _ = _make(db)
    one = await people.find_one({"n": 4})
    assert one is not None
    page = await service.find("people", {"_id": {"$oid": str(one["_id"])}})
    assert [d["n"] for d in page.documents] == [4]


async def test_unknown_fields_produce_warnings_not_errors(
    people_env: tuple[AsyncDatabase[Any], AsyncCollection[Any]],
) -> None:
    db, _ = people_env
    service, _ = _make(db)
    page = await service.find("people", {"nmae": "x"})
    assert page.documents == []
    assert any("did you mean 'name'" in w for w in page.warnings)


async def test_javascript_in_filter_is_refused(
    people_env: tuple[AsyncDatabase[Any], AsyncCollection[Any]],
) -> None:
    db, _ = people_env
    service, audit = _make(db)
    with pytest.raises(PolicyError, match="JavaScript") as caught:
        await service.find("people", {"$where": "this.n > 1"})
    assert caught.value.beanie_hint
    assert audit.events[-1].ok is False


REGEX_FORMS = [
    pytest.param({"$regex": "^user1"}, id="operator"),
    pytest.param({"$regex": "^user1", "$options": "i"}, id="operator-options"),
    pytest.param(
        {"$regularExpression": {"pattern": "^user1", "options": ""}},
        id="extended-json",
    ),
]


@pytest.mark.parametrize("form", REGEX_FORMS)
@pytest.mark.parametrize(
    "operation",
    ["find", "count", "distinct", "aggregate", "update", "delete"],
)
async def test_regex_switch_holds_for_every_operation_and_form(
    people_env: tuple[AsyncDatabase[Any], AsyncCollection[Any]],
    operation: str,
    form: dict[str, Any],
) -> None:
    db, people = people_env
    service, audit = _make(db, Mode.FULL, allow_regex=False)
    filter_doc = {"name": form}
    calls: dict[str, Callable[[], Awaitable[Any]]] = {
        "find": lambda: service.find("people", filter_doc),
        "count": lambda: service.count("people", filter_doc),
        "distinct": lambda: service.distinct("people", "n", filter_doc),
        "aggregate": lambda: service.aggregate(
            "people", [{"$match": filter_doc}]
        ),
        "update": lambda: service.update(
            "people", filter_doc, {"$set": {"x": 1}}, many=True, dry_run=True
        ),
        "delete": lambda: service.delete(
            "people", filter_doc, many=True, dry_run=True
        ),
    }
    with pytest.raises(PolicyError, match="regex") as caught:
        await calls[operation]()
    assert caught.value.beanie_hint
    assert audit.events[-1].ok is False
    assert await people.count_documents({}) == 10


async def test_regex_filters_work_when_allowed(
    people_env: tuple[AsyncDatabase[Any], AsyncCollection[Any]],
) -> None:
    db, _ = people_env
    service, _ = _make(db)
    page = await service.find(
        "people",
        {"name": {"$regularExpression": {"pattern": "^user1", "options": ""}}},
    )
    assert [d["name"] for d in page.documents] == ["user1"]
    assert await service.count("people", {"name": {"$regex": "^user"}}) == 10


async def test_denied_collections_cannot_be_read(
    people_env: tuple[AsyncDatabase[Any], AsyncCollection[Any]],
) -> None:
    db, _ = people_env
    service, _ = _make(db, collections_deny=(Name("people"),))
    with pytest.raises(PolicyError, match="not available") as caught:
        await service.find("people")
    assert caught.value.beanie_hint


async def test_long_strings_are_shortened() -> None:
    async with scratch_database("acc_svc_str") as db:
        await db["notes"].insert_one({"text": "x" * 500})
        service, _ = _make(db, max_string_len=50)
        page = await service.find("notes")
        assert len(page.documents[0]["text"]) < 120
        assert any("shortened" in note for note in page.notes)


async def test_whole_strings_keeps_a_long_string_whole_in_find_only() -> None:
    async with scratch_database("acc_svc_whole") as db:
        await db["notes"].insert_one({"text": "x" * 500})
        service, _ = _make(db, max_string_len=50)
        whole = await service.find("notes", whole_strings=True)
        assert whole.documents[0]["text"] == "x" * 500
        assert not any("shortened" in note for note in whole.notes)
        rows = await service.aggregate("notes", [{"$match": {}}])
        assert len(rows.documents[0]["text"]) < 120
        assert any("shortened" in note for note in rows.notes)


async def test_response_size_is_bounded() -> None:
    async with scratch_database("acc_svc_bytes") as db:
        await db["notes"].insert_many(
            [{"i": i, "text": "y" * 300} for i in range(20)]
        )
        service, _ = _make(db, max_response_bytes=2000)
        page = await service.find("notes", limit=20)
        assert 0 < len(page.documents) < 20
        assert page.truncated
        assert any("size" in note for note in page.notes)


async def test_single_document_larger_than_response_limit_reports_note() -> (
    None
):
    async with scratch_database("acc_svc_bigrow") as db:
        await db["blobs"].insert_one({"payload": "x" * 5000})
        service, _ = _make(
            db, Mode.FULL, max_response_bytes=1000, max_string_len=100_000
        )
        page = await service.find("blobs")
        assert page.documents == []
        assert page.truncated is True
        assert any("larger than the response limit" in n for n in page.notes)


async def test_count_and_distinct(
    people_env: tuple[AsyncDatabase[Any], AsyncCollection[Any]],
) -> None:
    db, _ = people_env
    service, audit = _make(db)
    assert await service.count("people", {"tag": "odd"}) == 5
    assert await service.count("people") == 10
    page = await service.distinct("people", "tag")
    assert sorted(page.documents) == ["even", "odd"]
    assert not page.truncated
    assert audit.events[-1].affected == 2


async def test_distinct_values_are_shortened_and_bounded() -> None:
    async with scratch_database("acc_svc_dist") as db:
        await db["notes"].insert_many(
            [{"text": "x" * 500}, {"text": "y" * 500}]
        )
        service, _ = _make(db, max_string_len=50)
        short = await service.distinct("notes", "text")
        assert all(len(value) < 120 for value in short.documents)
        assert any("shortened" in note for note in short.notes)

        await db["many_notes"].insert_many(
            [{"text": f"{i}-" + "z" * 300} for i in range(20)]
        )
        bounded, _ = _make(db, max_response_bytes=2000)
        page = await bounded.distinct("many_notes", "text")
        assert 0 < len(page.documents) < 20
        assert page.truncated
        assert any("size" in note for note in page.notes)


async def test_distinct_audit_records_with_deleted(
    people_env: tuple[AsyncDatabase[Any], AsyncCollection[Any]],
) -> None:
    db, _ = people_env
    service, audit = _make(db)
    await service.distinct("people", "name", with_deleted=True)
    await service.distinct("people", "name")
    assert audit.events[-2].detail["with_deleted"] is True
    assert audit.events[-1].detail["with_deleted"] is False


# ------------------------------------------------ aggregate & explain


async def test_aggregate_and_match_id_coercion(
    people_env: tuple[AsyncDatabase[Any], AsyncCollection[Any]],
) -> None:
    db, people = people_env
    service, _ = _make(db)
    grouped = await service.aggregate(
        "people",
        [
            {"$group": {"_id": "$tag", "total": {"$sum": "$n"}}},
            {"$sort": {"_id": 1}},
        ],
    )
    assert grouped.documents == [
        {"_id": "even", "total": 20},
        {"_id": "odd", "total": 25},
    ]
    one = await people.find_one({"n": 2})
    assert one is not None
    matched = await service.aggregate(
        "people", [{"$match": {"_id": str(one["_id"])}}]
    )
    assert [d["n"] for d in matched.documents] == [2]


async def test_string_id_coerced_inside_facet_and_lookup() -> None:
    async with scratch_database("acc_svc_depth") as db:
        first = ObjectId()
        await db["people"].insert_many(
            [{"_id": first, "n": 1}, {"_id": ObjectId(), "n": 2}]
        )
        await db["links"].insert_one({"to": 1})
        service, _ = _make(db, Mode.READ_ONLY)
        page = await service.aggregate(
            "people",
            [{"$facet": {"x": [{"$match": {"_id": str(first)}}]}}],
        )
        assert len(page.documents[0]["x"]) == 1
        joined = await service.aggregate(
            "links",
            [
                {
                    "$lookup": {
                        "from": "people",
                        "pipeline": [{"$match": {"_id": str(first)}}],
                        "as": "p",
                    }
                }
            ],
        )
        assert len(joined.documents[0]["p"]) == 1


async def test_pipeline_builder_count_passes_through_service() -> None:
    async with scratch_database("acc_svc_cntgate") as db:
        await db["rows"].insert_many([{"n": i} for i in range(4)])
        service, _ = _make(db)
        stages = PipelineBuilder().count("total").get_aggregation_pipeline()
        page = await service.aggregate("rows", stages)
        assert page.documents == [{"total": 4}]
        empty_stages = (
            PipelineBuilder()
            .filter({"n": 99})
            .count("total")
            .get_aggregation_pipeline()
        )
        empty = await service.aggregate("rows", empty_stages)
        assert empty.documents == [{"total": 0}]


async def test_aggregate_and_explain_never_write_even_in_full_mode(
    people_env: tuple[AsyncDatabase[Any], AsyncCollection[Any]],
) -> None:
    db, _ = people_env
    read_only, _ = _make(db)
    with pytest.raises(PolicyError, match=r"\$out") as caught:
        await read_only.aggregate("people", [{"$out": "copy"}])
    assert caught.value.beanie_hint

    service, audit = _make(db, Mode.FULL)
    for stage in ({"$out": "copy"}, {"$merge": {"into": "copy"}}):
        with pytest.raises(
            PolicyError, match="not allowed in a read"
        ) as agg_err:
            await service.aggregate("people", [stage])
        assert agg_err.value.beanie_hint
        with pytest.raises(
            PolicyError, match="not allowed in a read"
        ) as exp_err:
            await service.explain("people", [stage])
        assert exp_err.value.beanie_hint
    assert "copy" not in await db.list_collection_names()
    assert audit.events[-1].ok is False


async def test_malformed_write_stage_is_refused_and_audited(
    people_env: tuple[AsyncDatabase[Any], AsyncCollection[Any]],
) -> None:
    db, _ = people_env
    service, audit = _make(db, Mode.FULL)
    with pytest.raises(AccessError, match="not allowed in a read") as agg_err:
        await service.aggregate("people", [{"$merge": 5}])
    assert agg_err.value.beanie_hint
    assert audit.events[-1].ok is False


async def test_slow_query_raises_access_error(
    people_env: tuple[AsyncDatabase[Any], AsyncCollection[Any]],
) -> None:
    db, _ = people_env
    service, _ = _make(db, max_time_ms=1)
    with pytest.raises(AccessError, match="time") as caught:
        await service.aggregate(
            "people",
            [
                {
                    "$addFields": {
                        "x": {
                            "$reduce": {
                                "input": {"$range": [0, 5_000_000]},
                                "initialValue": 0,
                                "in": {"$add": ["$$value", "$$this"]},
                            }
                        }
                    }
                }
            ],
        )
    assert caught.value.beanie_hint


# --------------------------------------------------- estimated_count faults


async def test_estimated_count_timeout_returns_none_and_other_error_raises() -> (
    None
):
    name = unique_database_name("acc_svc_est")
    client: AsyncMongoClient[Any]
    async with AsyncMongoClient(
        server_dsn(), appName=unique_app_name()
    ) as client:
        db: AsyncDatabase[Any] = client[name]
        try:
            await db["orders"].insert_many([{"n": i} for i in range(6)])
            service, audit = _make(db, Mode.FULL)
            async with failpoint(
                client,
                data={"failCommands": ["count"], "errorCode": 50},
            ):
                assert await service.estimated_count("orders") is None
            assert audit.events[-1].ok is True

            async with failpoint(
                client,
                data={"failCommands": ["count"], "errorCode": 13},
            ):
                with pytest.raises(
                    ExternalError, match="Unauthorized"
                ) as caught:
                    await service.estimated_count("orders")
                assert caught.value.beanie_code == "database_failed"
                assert caught.value.beanie_hint
            assert audit.events[-1].ok is False
            assert audit.events[-1].operation == "estimated_count"
        finally:
            await client.drop_database(name)


# -------------------------------------------- validators & wrong input types


@pytest.mark.parametrize(
    "projection, expected_match",
    [
        ({"n": 1, "name": 0}, "include|exclude|mix"),
        ({"n": {"$where": "1"}}, "JavaScript"),
        (["n"], "mapping|object"),
    ],
)
async def test_bad_projection_is_refused(
    people_env: tuple[AsyncDatabase[Any], AsyncCollection[Any]],
    projection: Any,
    expected_match: str,
) -> None:
    db, _ = people_env
    service, _ = _make(db)
    with pytest.raises(PolicyError, match=expected_match) as caught:
        await service.find("people", projection=projection)
    assert caught.value.beanie_hint


async def test_good_projections_and_unknown_projection_field_warning(
    people_env: tuple[AsyncDatabase[Any], AsyncCollection[Any]],
) -> None:
    db, _ = people_env
    service, _ = _make(db)
    inc = await service.find("people", projection={"n": 1, "_id": 0})
    assert set(inc.documents[0]) == {"n"}
    exc = await service.find("people", projection={"name": 0, "_id": 0})
    assert "name" not in exc.documents[0]
    sliced = await service.find("people", projection={"n": {"$slice": 1}})
    assert sliced.documents
    warned = await service.find("people", projection={"nn": 1})
    assert any("nn" in w for w in warned.warnings)


@pytest.mark.parametrize(
    "changes, expected_match",
    [
        ({"$foo": {"n": 1}}, r"\$foo|operator"),
        ({"$set": 5}, r"\$set|mapping|object"),
        ({"$set": {"n": {"$where": "1"}}}, "JavaScript"),
        ({}, "operators"),
    ],
)
async def test_bad_update_is_refused(
    people_env: tuple[AsyncDatabase[Any], AsyncCollection[Any]],
    changes: dict[str, Any],
    expected_match: str,
) -> None:
    db, _ = people_env
    service, _ = _make(db, Mode.FULL)
    with pytest.raises(PolicyError, match=expected_match) as caught:
        await service.update("people", {"n": 1}, changes)
    assert caught.value.beanie_hint


async def test_unknown_update_field_produces_warning(
    people_env: tuple[AsyncDatabase[Any], AsyncCollection[Any]],
) -> None:
    db, _ = people_env
    service, _ = _make(db, Mode.FULL)
    result = await service.update("people", {"n": 1}, {"$set": {"nmae": "x"}})
    assert any("nmae" in w for w in result.warnings)


async def test_wrong_input_types_raise_policy_error_with_hint(
    people_env: tuple[AsyncDatabase[Any], AsyncCollection[Any]],
) -> None:
    db, _ = people_env
    service, audit = _make(db, Mode.FULL)
    bad_update: Any = [{"$set": {"a": 1}}]
    bad_sort: Any = {"n": "up"}
    bad_items: Any = {"n": 1}.items()
    bad_list: Any = [1]
    bad_calls: tuple[Callable[[], Awaitable[Any]], ...] = (
        lambda: service.update("people", {"n": 1}, bad_update),
        lambda: service.find("people", sort=bad_sort),
        lambda: service.find("people", bad_items),
        lambda: service.count("people", bad_list),
    )
    for call in bad_calls:
        with pytest.raises(PolicyError) as caught:
            await call()
        assert "internal error" not in str(caught.value)
        assert caught.value.beanie_hint
    assert all("internal" not in (e.error or "") for e in audit.events)


# ------------------------------------------------------------------ writes


async def test_writes_are_refused_in_read_only(
    people_env: tuple[AsyncDatabase[Any], AsyncCollection[Any]],
) -> None:
    db, people = people_env
    service, audit = _make(db)
    with pytest.raises(PolicyError, match="Add is not among") as caught:
        await service.insert("people", [{"n": 100}])
    assert caught.value.beanie_hint
    assert await people.count_documents({}) == 10
    assert audit.events[-1].ok is False


async def test_insert_and_bounds_and_dry_run(
    people_env: tuple[AsyncDatabase[Any], AsyncCollection[Any]],
) -> None:
    db, people = people_env
    service, _ = _make(db, Mode.NO_DELETE, max_affected=2)
    dry = await service.insert("people", [{"n": 99}], dry_run=True)
    assert (dry.dry_run, dry.matched, dry.affected) == (True, 1, 0)
    assert await people.count_documents({}) == 10
    with pytest.raises(PolicyError, match="nothing to insert") as empty_err:
        await service.insert("people", [], dry_run=True)
    assert empty_err.value.beanie_hint
    with pytest.raises(PolicyError, match="at most 2") as cap_err:
        await service.insert("people", [{"n": i} for i in range(3)])
    assert cap_err.value.beanie_hint
    result = await service.insert("people", [{"n": 100}, {"n": 101}])
    assert result.affected == 2
    assert len(result.ids) == 2
    assert await people.count_documents({}) == 12


async def test_half_written_insert_is_audited_with_written_count() -> None:
    async with scratch_database("acc_svc_half") as db:
        await init_on(db, *MODELS.values())
        service, audit = _make(db, Mode.FULL)
        rows = [{"_id": i, "n": i} for i in range(6)]
        rows[4]["_id"] = 1
        with pytest.raises(ExternalError, match="database refused") as caught:
            await service.insert("fresh", rows)
        assert caught.value.beanie_code == "database_failed"
        assert caught.value.beanie_hint
        assert await db["fresh"].count_documents({}) == 4
        event = audit.events[-1]
        assert event.ok is False
        assert event.affected == 4


async def test_update_one_and_many_and_expected_count(
    people_env: tuple[AsyncDatabase[Any], AsyncCollection[Any]],
) -> None:
    db, people = people_env
    service, _ = _make(db, Mode.NO_DELETE)
    one = await service.update(
        "people", {"n": 3}, {"$set": {"name": "renamed"}}
    )
    assert (one.matched, one.affected) == (1, 1)
    found = await people.find_one({"n": 3})
    assert found is not None
    assert found["name"] == "renamed"

    noop = await service.update("people", {"n": 2}, {"$set": {"n": 2}})
    assert (noop.matched, noop.affected) == (1, 0)

    with pytest.raises(PolicyError, match="matches 5") as ambig:
        await service.update("people", {"tag": "odd"}, {"$set": {"x": 1}})
    assert ambig.value.beanie_hint
    assert await people.count_documents({"x": 1}) == 0

    with pytest.raises(ExpectedCountError, match="expected 3") as caught:
        await service.update(
            "people",
            {"tag": "odd"},
            {"$set": {"x": 1}},
            many=True,
            expected_count=3,
        )
    assert isinstance(caught.value, PolicyError)
    assert (caught.value.expected, caught.value.found) == (3, 5)
    assert caught.value.beanie_hint
    assert await people.count_documents({"x": 1}) == 0

    dry = await service.update(
        "people", {"tag": "odd"}, {"$set": {"x": 1}}, many=True, dry_run=True
    )
    assert (dry.matched, dry.affected, dry.dry_run) == (5, 0, True)
    assert await people.count_documents({"x": 1}) == 0

    many = await service.update(
        "people",
        {"tag": "odd"},
        {"$set": {"x": 1}},
        many=True,
        expected_count=5,
    )
    assert many.affected == 5


async def test_single_update_binds_to_counted_id() -> None:
    log = CommandLog()
    async with scratch_database("acc_svc_updid", listeners=[log]) as db:
        await init_on(db, *MODELS.values())
        await db["orders"].insert_many(
            [{"n": i, "memo": f"m{i}"} for i in range(4)]
        )
        service, audit = _make(db, Mode.FULL)
        log.clear()
        result = await service.update(
            "orders", {"n": 2}, {"$set": {"memo": "z"}}
        )
        assert (result.matched, result.affected) == (1, 1)
        named = result.ids[0]
        updates = [
            cmd
            for name, cmd in zip(log.names, log.commands, strict=True)
            if name == "update"
        ]
        assert len(updates) == 1
        assert updates[0]["updates"][0]["q"] == {
            "$and": [{"_id": {"$in": [named]}}, {"n": 2}]
        }
        row = await db["orders"].find_one({"memo": "z"})
        assert row is not None
        assert named == row["_id"]
        assert audit.events[-1].detail["ids"] == [str(named)]


async def test_update_guards_max_affected_empty_filter_replacement_and_js(
    people_env: tuple[AsyncDatabase[Any], AsyncCollection[Any]],
) -> None:
    db, _ = people_env
    capped, _ = _make(db, Mode.NO_DELETE, max_affected=4)
    with pytest.raises(PolicyError, match="more than 4") as cap_err:
        await capped.update(
            "people", {"tag": "odd"}, {"$set": {"x": 1}}, many=True
        )
    assert cap_err.value.beanie_hint

    service, _ = _make(db, Mode.NO_DELETE)
    with pytest.raises(PolicyError, match="empty filter") as empty_err:
        await service.update("people", {}, {"$set": {"x": 1}}, many=True)
    assert empty_err.value.beanie_hint
    with pytest.raises(PolicyError, match="operators") as op_err:
        await service.update("people", {"n": 1}, {"name": "whole new doc"})
    assert op_err.value.beanie_hint
    with pytest.raises(PolicyError, match="JavaScript") as js_err:
        await service.update(
            "people",
            {"n": 1},
            {
                "$set": {
                    "x": {"$function": {"body": "1", "args": [], "lang": "js"}}
                }
            },
        )
    assert js_err.value.beanie_hint

    loose, _ = _make(
        db, Mode.NO_DELETE, allow_unbounded_write=True, max_affected=1000
    )
    result = await loose.update("people", {}, {"$set": {"x": 1}}, many=True)
    assert result.affected == 10


async def test_delete_modes_expected_count_dry_run_and_string_id(
    people_env: tuple[AsyncDatabase[Any], AsyncCollection[Any]],
) -> None:
    db, people = people_env
    no_del, _ = _make(db, Mode.NO_DELETE)
    with pytest.raises(PolicyError, match="Delete is not among") as del_err:
        await no_del.delete("people", {"n": 1})
    assert del_err.value.beanie_hint
    assert await people.count_documents({}) == 10

    service, _ = _make(db, Mode.FULL)
    dry = await service.delete(
        "people", {"tag": "odd"}, many=True, dry_run=True
    )
    assert len(dry.ids) == 5
    assert await people.count_documents({}) == 10

    one_res = await service.delete("people", {"n": 1})
    assert one_res.affected == 1
    assert await people.count_documents({}) == 9

    seven = await people.find_one({"n": 7})
    assert seven is not None
    by_id = await service.delete("people", {"_id": str(seven["_id"])})
    assert by_id.affected == 1

    with pytest.raises(ExpectedCountError, match="expected 4") as count_err:
        await service.delete(
            "people", {"tag": "even"}, many=True, expected_count=4
        )
    assert (count_err.value.expected, count_err.value.found) == (4, 5)
    assert count_err.value.beanie_hint
    many = await service.delete(
        "people", {"tag": "even"}, many=True, expected_count=5
    )
    assert many.affected == 5


async def test_privileges_lower_mode_and_collections_listing(
    people_env: tuple[AsyncDatabase[Any], AsyncCollection[Any]],
) -> None:
    db, _ = people_env
    read_only_user = Privileges(
        restricted=True,
        resources=((db.name, "", frozenset({"find"})),),
    )
    service, _ = _make(db, Mode.FULL, privileges=read_only_user)
    assert await service.count("people") == 10
    with pytest.raises(PolicyError, match="Add is not among") as caught:
        await service.insert("people", [{"n": 1}])
    assert caught.value.beanie_hint

    no_del, _ = _make(db, Mode.NO_DELETE)
    info = {item.name: item for item in await no_del.collections()}
    assert Right.CREATE in info["people"].rights
    assert Right.DELETE not in info["people"].rights
    assert not any(name.startswith("system.") for name in info)


# ------------------------------------------------------- for_request & scope


async def test_for_request_audits_under_its_own_user_and_shares_schema() -> (
    None
):
    async with scratch_database("acc_svc_req") as db:
        await init_on(db, Doc, Client)
        await db["docs"].insert_many(
            [
                {"n": 1, "tenant": "a"},
                {"n": 2, "tenant": "b"},
                {"n": 3, "tenant": "b"},
            ]
        )
        await db["clients"].insert_many([{"n": 1, "name": "x"}])

        audit = MemoryAudit()
        shared = DataService(
            db, Policy(mode=Mode.FULL), audit=audit, user="base", models=MODELS
        )
        assert await shared.count("docs") == 3
        found = await shared.find("docs", {"tenant": "b"})
        assert sorted(row["n"] for row in found.documents) == [2, 3]

        joined = await shared.aggregate(
            "docs",
            [
                {
                    "$lookup": {
                        "from": "clients",
                        "localField": "n",
                        "foreignField": "n",
                        "as": "client",
                    }
                }
            ],
        )
        by_n = {row["n"]: row["client"] for row in joined.documents}
        assert by_n[1][0]["name"] == "x"
        assert by_n[2] == []

        ann = shared.for_request(user="ann")
        bob = shared.for_request(user="bob")

        audit.events.clear()
        await ann.count("docs")
        await bob.count("docs")
        await shared.count("docs")
        await shared.for_request().count("docs")
        users = [e.user for e in audit.events if e.operation == "count"]
        assert users == ["ann", "bob", "base", "base"]


# ------------------------------------------------------------------- audit


async def test_every_call_is_audited_without_document_contents(
    people_env: tuple[AsyncDatabase[Any], AsyncCollection[Any]],
) -> None:
    db, _ = people_env
    service, audit = _make(db, Mode.NO_DELETE)
    await service.find("people", {"n": 1})
    await service.update("people", {"n": 1}, {"$set": {"x": 1}})
    with pytest.raises(PolicyError, match="Delete is not among") as caught:
        await service.delete("people", {"n": 1})
    assert caught.value.beanie_hint
    operations = [(e.operation, e.ok) for e in audit.events]
    assert operations == [
        ("find", True),
        ("update", True),
        ("delete", False),
    ]
    assert audit.events[1].collection == "people"
    assert audit.events[1].affected == 1
    assert audit.events[2].error
    assert "user1" not in repr(audit.events)


async def test_reads_share_audit_keys_and_insert_audit_has_field_names_only(
    people_env: tuple[AsyncDatabase[Any], AsyncCollection[Any]],
) -> None:
    db, _ = people_env
    service, audit = _make(db, Mode.FULL)
    await service.find(
        "people",
        {"tag": "odd"},
        projection={"n": 1},
        sort={"n": -1},
        limit=2,
        skip=1,
        with_deleted=True,
    )
    found = audit.events[-1].detail
    await service.count("people", {"tag": "odd"}, with_deleted=True)
    counted = audit.events[-1].detail
    await service.distinct("people", "tag", {"tag": "odd"}, with_deleted=True)
    listed = audit.events[-1].detail
    for detail in (found, counted, listed):
        assert detail["filter"] == {"tag": "..."}
        assert detail["with_deleted"] is True
    assert found["projection"] == ["n"]
    assert found["sort"] == ["n"]
    assert found["limit"] == 2
    assert found["skip"] == 1

    await service.insert(
        "notes", [{"title": "t1", "secret": "s3cret"}, {"title": "t2"}]
    )
    ins = audit.events[-1].detail
    assert ins["fields"] == ["secret", "title"]
    assert ins["documents"] == 2
    assert "s3cret" not in str(audit.events[-1])


async def test_write_events_carry_ids_and_cap_at_fifty() -> None:
    async with scratch_database("acc_svc_ids") as db:
        await init_on(db, *MODELS.values())
        service, audit = _make(db, Mode.FULL, max_affected=100)
        ins = await service.insert("things", [{"n": 1}, {"n": 2}])
        assert audit.events[-1].detail["ids"] == to_ejson(ins.ids)
        assert audit.events[-1].detail["ids_total"] == 2

        await db["many"].insert_many([{"n": i} for i in range(80)])
        await service.update(
            "many", {"n": {"$gte": 0}}, {"$set": {"x": 1}}, many=True
        )
        assert audit.events[-1].detail["ids_total"] == 80
        assert len(audit.events[-1].detail["ids"]) == 50

        await service.delete("things", {"n": 1}, many=False)
        assert audit.events[-1].detail["ids_total"] == 1


async def test_the_schema_of_a_model_is_audited_and_needs_read(
    people_env: tuple[AsyncDatabase[Any], AsyncCollection[Any]],
) -> None:
    db, _ = people_env
    service, audit = _make(db, Mode.READ_ONLY)
    schema = await service.schema("people")
    assert {field.name for field in schema.root.fields} >= {"n", "name", "tag"}
    assert audit.events[-1].operation == "schema"
    assert audit.events[-1].ok is True

    denied_audit = MemoryAudit()
    denied = DataService(
        db,
        Policy(collections_deny=(Name("people"),)),
        audit=denied_audit,
        models=MODELS,
    )
    with pytest.raises(PolicyError, match="not available") as caught:
        await denied.schema("people")
    assert caught.value.beanie_hint
    assert denied_audit.events[-1].ok is False


class _BrokenAudit:
    def record(self, event: AuditEvent) -> None:
        _ = event
        raise OSError("disk full")


async def test_failing_audit_sink_does_not_hide_finished_write(
    people_env: tuple[AsyncDatabase[Any], AsyncCollection[Any]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    db, people = people_env
    service = DataService(
        db, Policy(mode=Mode.FULL), audit=_BrokenAudit(), models=MODELS
    )
    logger = logging.getLogger("beanie.audit")
    logger.addHandler(caplog.handler)
    try:
        result = await service.update(
            "people", {"n": 1}, {"$set": {"seen": 1}}, many=False
        )
    finally:
        logger.removeHandler(caplog.handler)
    assert result.affected == 1
    assert await people.count_documents({"seen": 1}) == 1
    failures = [
        r for r in caplog.records if "failed to record" in r.getMessage()
    ]
    assert failures
    assert failures[0].levelname == "ERROR"
    assert failures[0].exc_info is not None
    assert "disk full" in str(failures[0].exc_info[1])


async def test_audit_user_attribution_and_default(
    people_env: tuple[AsyncDatabase[Any], AsyncCollection[Any]],
) -> None:
    db, _ = people_env
    audit = MemoryAudit()
    named = DataService(
        db,
        Policy(mode=Mode.READ_ONLY),
        audit=audit,
        user="bob",
        models=MODELS,
    )
    await named.find("people")
    assert {event.user for event in audit.events} == {"bob"}
    assert audit.events[-1].to_dict()["user"] == "bob"

    anon, anon_audit = _make(db)
    await anon.find("people")
    assert anon_audit.events[-1].user is None


# ------------------------------------------------- error handling & scrubbing


SECRET_DRIVER_MSG = (
    "not authorized on shop to execute command "
    "{ find: 'people', filter: { ssn: '123-45' } } "
    "on host db-3.internal:27099"
)


async def test_unexpected_errors_become_access_errors_without_leaking_text(
    people_env: tuple[AsyncDatabase[Any], AsyncCollection[Any]],
) -> None:
    db, _ = people_env
    service, audit = _make(db)

    async def broken() -> None:
        await asyncio.sleep(0)
        raise ValueError("secret internal detail")

    with pytest.raises(AccessError) as caught:
        await service._audited("find", "people", {}, broken)
    assert "internal error" in caught.value.message
    assert "ValueError" in caught.value.message
    assert "secret internal detail" not in str(caught.value)
    assert isinstance(caught.value.__cause__, ValueError)
    assert caught.value.beanie_hint
    assert audit.events[-1].ok is False
    assert audit.events[-1].operation == "find"


async def test_database_errors_are_scrubbed_in_exception_audit_and_log(
    people_env: tuple[AsyncDatabase[Any], AsyncCollection[Any]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    db, _ = people_env
    service, audit = _make(db)

    async def refused() -> None:
        await asyncio.sleep(0)
        raise OperationFailure(
            SECRET_DRIVER_MSG, code=13, details={"codeName": "Unauthorized"}
        )

    with pytest.raises(ExternalError) as caught:
        await service._audited("find", "people", {}, refused)
    shown = str(caught.value)
    assert "Unauthorized" in shown
    for leaked in ("ssn", "db-3", "people"):
        assert leaked not in shown
    assert "Unauthorized" in (audit.events[-1].error or "")
    assert "db-3.internal" not in (audit.events[-1].error or "")

    async def down() -> None:
        await asyncio.sleep(0)
        raise ServerSelectionTimeoutError(
            "db-3.internal:27099: connection refused"
        )

    with pytest.raises(ExternalError) as timeout_err:
        await service._audited("find", "people", {}, down)
    assert "ServerSelectionTimeoutError" in str(timeout_err.value)
    assert "db-3" not in str(timeout_err.value)

    async def refused_no_code_name() -> None:
        await asyncio.sleep(0)
        raise OperationFailure(SECRET_DRIVER_MSG, code=13)

    with (
        caplog.at_level(logging.WARNING, logger="beanie.platform.access"),
        pytest.raises(ExternalError),
    ):
        await service._audited("find", "people", {}, refused_no_code_name)
    assert "db-3.internal" not in caplog.text
    assert "OperationFailure" in caplog.text
    assert "db-3.internal" not in (audit.events[-1].error or "")
    assert "OperationFailure" in (audit.events[-1].error or "")


async def test_real_database_failure_is_external_and_access_error_with_hint(
    people_env: tuple[AsyncDatabase[Any], AsyncCollection[Any]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    db, _ = people_env
    service, audit = _make(db, Mode.FULL)
    with pytest.raises(ExternalError) as info:
        await service.find("people", {"$expr": {"$nope": 1}})
    error = info.value
    assert isinstance(error, AccessError)
    assert error.beanie_code == "database_failed"
    assert isinstance(error.__cause__, pymongo_errors.OperationFailure)
    assert error.message.startswith("the database refused the request")
    assert "$nope" not in error.message
    assert (
        error.beanie_hint == "Look at the log of the database for the details."
    )

    await service.insert("keys", [{"_id": "secret-value-123"}])
    with (
        caplog.at_level(logging.WARNING, logger="beanie.platform.access"),
        pytest.raises(ExternalError),
    ):
        await service.insert("keys", [{"_id": "secret-value-123"}])
    assert "secret-value-123" not in caplog.text
    assert "(DuplicateKey, code 11000)" in caplog.text
    audit_err = audit.events[-1].error or ""
    assert "secret-value-123" not in audit_err
    assert audit_err.startswith("the database refused the request")
