"""Scenarios of the MCP tools on a fresh database and with typed values: ids, dates, numbers, enums and nulls."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

import pytest
from bson import Decimal128, ObjectId
from pydantic import BaseModel
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie.fields import PydanticObjectId
from beanie.platform.mcp._server import build_server
from tests.support.database import init_on, scratch_database
from tests.support.mcp import LocalAssistant

pytestmark = pytest.mark.scenario

mcp = pytest.importorskip("mcp")

ALL = "*:view,query,add,change,delete"


async def _row(
    db: AsyncDatabase[Any], name: str, **filter: Any
) -> dict[str, Any]:
    """The stored document, read from the database as it is."""
    row = await db[name].find_one(filter)
    assert row is not None
    return row


def _insert(collection: str, *documents: dict[str, Any]) -> dict[str, Any]:
    return {
        "way": "object",
        "step": "insert",
        "collection": collection,
        "documents": list(documents),
    }


def _query(collection: str, *pipeline: dict[str, Any]) -> dict[str, Any]:
    return {"collection": collection, "pipeline": list(pipeline)}


class Note(Document):
    title: str


async def test_mcp_01_a_fresh_database_answers_and_takes_the_first_document() -> (
    None
):
    async with scratch_database("mcp_cold") as db:
        await init_on(db, Note, skip_indexes=True)
        box = LocalAssistant(db, "Note:view,query,add", models=[Note])
        assert await db.list_collection_names() == []
        listing = await box.call("describe", {})
        assert listing["ok"] is True
        assert listing["collections"] == [
            {
                "name": "Note",
                "documents": 0,
                "can": ["aggregate", "insert", "read"],
            }
        ]
        models = await box.call("describe", {"topic": "models"})
        (note,) = [m for m in models["models"] if m["model"] == "Note"]
        assert note["state"] == "collection: not created yet"
        empty = await box.call("query", _query("Note"))
        assert empty["ok"] is True
        assert empty["documents"] == []
        assert empty["count"] == 0
        assert empty["exact"] is True
        added = await box.call("change", _insert("Note", {"title": "hello"}))
        assert added["ok"] is True, added
        assert added["affected"] == 1
        (new_id,) = added["ids"]
        read = await box.call("query", _query("Note"))
        assert read["documents"] == [{"_id": new_id, "title": "hello"}]
        assert len(new_id) == 24
        assert await db["Note"].find_one({"_id": ObjectId(new_id)}) == {
            "_id": ObjectId(new_id),
            "title": "hello",
        }


class Ticket(Document):
    label: str = ""
    state: str = "open"


class Parent(Document):
    ticket: PydanticObjectId
    name: str = ""


@pytest.fixture
async def desk() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("mcp_ids") as db:
        await init_on(db, Ticket, Parent, skip_indexes=True)
        yield db


async def test_mcp_13_a_text_object_id_is_matched_at_every_level(
    desk: AsyncDatabase[Any],
) -> None:
    box = LocalAssistant(desk, ALL, models=[Ticket, Parent])
    added = await box.call(
        "change", _insert("Ticket", {"label": "a"}, {"label": "b"})
    )
    assert added["ok"] is True, added
    read = await box.call("query", _query("Ticket", {"$sort": {"label": 1}}))
    first = read["documents"][0]["_id"]
    assert len(first) == 24
    int(first, 16)
    linked = await box.call(
        "change", _insert("Parent", {"ticket": first, "name": "p"})
    )
    assert linked["ok"] is True, linked
    top = await box.call("query", _query("Ticket", {"$match": {"_id": first}}))
    assert [d["label"] for d in top["documents"]] == ["a"]
    joined = await box.call(
        "query",
        _query(
            "Parent",
            {
                "$lookup": {
                    "from": "Ticket",
                    "pipeline": [{"$match": {"_id": first}}],
                    "as": "t",
                }
            },
        ),
    )
    assert joined["ok"] is True, joined
    assert [t["label"] for t in joined["documents"][0]["t"]] == ["a"]
    union = await box.call(
        "query",
        _query(
            "Parent",
            {
                "$unionWith": {
                    "coll": "Ticket",
                    "pipeline": [{"$match": {"_id": first}}],
                }
            },
        ),
    )
    assert union["ok"] is True, union
    assert [d.get("label") for d in union["documents"] if "label" in d] == [
        "a"
    ]
    faceted = await box.call(
        "query",
        _query(
            "Ticket",
            {"$facet": {"one": [{"$match": {"_id": first}}]}},
        ),
    )
    assert faceted["ok"] is True, faceted
    assert [d["label"] for d in faceted["documents"][0]["one"]] == ["a"]
    updated = await box.call(
        "change",
        {
            "way": "query",
            "step": "update",
            "collection": "Ticket",
            "filter": {"_id": first},
            "update": {"$set": {"state": "closed"}},
        },
    )
    assert updated["ok"] is True, updated
    assert updated["affected"] == 1
    states = {d["label"]: d["state"] async for d in desk["Ticket"].find({})}
    assert states == {"a": "closed", "b": "open"}


class IntDoc(Document):
    id: int
    name: str = ""


class StrDoc(Document):
    id: str
    name: str = ""


async def test_mcp_14_text_ids_follow_the_declared_id_type() -> None:
    async with scratch_database("mcp_idtypes") as db:
        await init_on(db, IntDoc, StrDoc, skip_indexes=True)
        box = LocalAssistant(db, ALL, models=[IntDoc, StrDoc])
        hexid = "507f1f77bcf86cd799439011"
        big = 5_000_000_001
        added = await box.call(
            "change",
            _insert(
                "IntDoc", {"_id": 7, "name": "s"}, {"_id": big, "name": "b"}
            ),
        )
        assert added["ok"] is True, added
        added = await box.call(
            "change", _insert("StrDoc", {"_id": hexid, "name": "h"})
        )
        assert added["ok"] is True, added
        one = await box.call(
            "query", _query("IntDoc", {"$match": {"_id": "7"}})
        )
        assert [d["name"] for d in one["documents"]] == ["s"]
        both = await box.call(
            "query",
            _query(
                "IntDoc",
                {"$match": {"_id": {"$in": ["7", "5000000001"]}}},
                {"$sort": {"name": 1}},
            ),
        )
        assert [d["name"] for d in both["documents"]] == ["b", "s"]
        text = await box.call(
            "query", _query("StrDoc", {"$match": {"_id": hexid}})
        )
        assert [d["name"] for d in text["documents"]] == ["h"]
        stored = await db["StrDoc"].find_one({})
        assert stored is not None
        assert stored["_id"] == hexid
        assert isinstance(stored["_id"], str)


class Invoice(Document):
    amount: Decimal

    class Settings:
        use_state_management = True


def _change(collection: str, ident: str, **fields: Any) -> dict[str, Any]:
    return {
        "way": "object",
        "step": "change",
        "collection": collection,
        "filter": {"_id": ident},
        **fields,
    }


async def test_mcp_15_decimals_are_read_exactly_and_written_by_both_ways() -> (
    None
):
    async with scratch_database("mcp_decimal") as db:
        await init_on(db, Invoice, skip_indexes=True)
        box = LocalAssistant(db, ALL, models=[Invoice])
        added = await box.call(
            "change",
            _insert(
                "Invoice",
                {"amount": "19.95"},
                {"amount": {"$numberDecimal": "0.10"}},
            ),
        )
        assert added["ok"] is True, added
        inserted = [row async for row in db["Invoice"].find({})]
        assert all(isinstance(row["amount"], Decimal128) for row in inserted)
        assert {str(row["amount"]) for row in inserted} == {"19.95", "0.10"}
        read = await box.call(
            "query", _query("Invoice", {"$sort": {"amount": 1}})
        )
        assert [d["amount"] for d in read["documents"]] == ["0.10", "19.95"]
        by_amount = {d["amount"]: d["_id"] for d in read["documents"]}
        changed = await box.call(
            "change",
            _change("Invoice", by_amount["19.95"], set={"amount": "20.05"}),
        )
        assert changed["ok"] is True, changed
        updated = await box.call(
            "change",
            {
                "way": "query",
                "step": "update",
                "collection": "Invoice",
                "filter": {"_id": by_amount["0.10"]},
                "update": {"$set": {"amount": {"$numberDecimal": "21.00"}}},
            },
        )
        assert updated["ok"] is True, updated
        raw = [row async for row in db["Invoice"].find({})]
        assert len(raw) == 2
        assert all(isinstance(row["amount"], Decimal128) for row in raw)
        assert {str(row["amount"]) for row in raw} == {"20.05", "21.00"}
        after = await box.call(
            "query", _query("Invoice", {"$sort": {"amount": 1}})
        )
        assert [d["amount"] for d in after["documents"]] == ["20.05", "21.00"]
        stored = {i.amount for i in await Invoice.find_all().to_list()}
        assert stored == {Decimal("20.05"), Decimal("21.00")}


class Event(Document):
    at_utc: datetime
    at_naive: datetime | None = None

    class Settings:
        use_state_management = True


async def test_mcp_16_dates_are_read_back_as_utc_text_and_filter_by_range() -> (
    None
):
    async with scratch_database("mcp_dates") as db:
        await init_on(db, Event, skip_indexes=True)
        box = LocalAssistant(db, ALL, models=[Event])
        added = await box.call(
            "change",
            _insert(
                "Event",
                {"at_utc": {"$date": "2026-05-01T12:00:00Z"}},
                {"at_utc": "2026-05-01T14:00:00+02:00"},
                {"at_utc": {"$date": "2026-04-01T00:00:00Z"}},
                {
                    "at_utc": {"$date": "2026-05-02T00:00:00Z"},
                    "at_naive": "2026-05-01T14:00:00",
                },
            ),
        )
        assert added["ok"] is True, added
        read = await box.call(
            "query",
            _query(
                "Event",
                {
                    "$match": {
                        "at_utc": {"$gte": {"$date": "2026-05-01T00:00:00Z"}}
                    }
                },
            ),
        )
        assert read["ok"] is True, read
        values = [d["at_utc"] for d in read["documents"]]
        assert len(values) == 3
        assert all(isinstance(v, str) and v.endswith("Z") for v in values)
        assert sorted(datetime.fromisoformat(v) for v in values) == [
            datetime(2026, 5, 1, 12, tzinfo=UTC),
            datetime(2026, 5, 1, 12, tzinfo=UTC),
            datetime(2026, 5, 2, tzinfo=UTC),
        ]
        (naive,) = [d for d in read["documents"] if d.get("at_naive")]
        assert naive["at_naive"] == "2026-05-01T14:00:00.000Z"
        stored = await _row(db, "Event", at_naive={"$ne": None})
        assert stored["at_naive"] == datetime(2026, 5, 1, 14)
        assert stored["at_naive"].tzinfo is None


class Status(StrEnum):
    NEW = "new"
    DONE = "done"


class Owner(BaseModel):
    name: str
    tier: int = 0


class Metric(Document):
    status: Status = Status.NEW
    active: bool = True
    score: float = 0.0
    tags: list[str] = []
    meta: dict[str, int] = {}
    owner: Owner | None = None

    class Settings:
        use_state_management = True


async def test_mcp_17_typed_values_round_trip_as_strict_json() -> None:
    async with scratch_database("mcp_metric") as db:
        await init_on(db, Metric, skip_indexes=True)
        box = LocalAssistant(db, ALL, models=[Metric])
        added = await box.call(
            "change",
            _insert(
                "Metric",
                {
                    "status": "new",
                    "active": True,
                    "score": 1.5,
                    "tags": ["a", "b"],
                    "meta": {"x": 1},
                    "owner": {"name": "ann", "tier": 1},
                },
                {"score": {"$numberDouble": "NaN"}},
            ),
        )
        assert added["ok"] is True, added
        first, second = added["ids"]
        changed = await box.call(
            "change",
            _change(
                "Metric",
                first,
                set={"status": "done", "owner": {"name": "bob", "tier": 2}},
            ),
        )
        assert changed["ok"] is True, changed
        read = await box.call(
            "query", _query("Metric", {"$sort": {"score": -1}})
        )
        rows = {d["_id"]: d for d in read["documents"]}
        assert rows[first]["status"] == "done"
        assert rows[first]["owner"] == {"name": "bob", "tier": 2}
        assert rows[first]["tags"] == ["a", "b"]
        assert rows[first]["meta"] == {"x": 1}
        assert rows[first]["active"] is True
        assert rows[second]["score"] == {"$numberDouble": "NaN"}
        json.dumps(read, allow_nan=False)
        async with mcp.Client(
            build_server(box.box, name="t", version="1")
        ) as client:
            called = await client.call_tool(
                "query", _query("Metric", {"$sort": {"score": -1}})
            )
        assert called.is_error is False
        structured = called.structured_content
        assert structured is not None
        assert json.loads(called.content[0].text) == structured
        json.dumps(structured, allow_nan=False)
        by_id = {d["_id"]: d for d in structured["documents"]}
        assert by_id[first]["status"] == "done"
        assert by_id[first]["owner"] == {"name": "bob", "tier": 2}
        assert by_id[second]["score"] == {"$numberDouble": "NaN"}


class KeepDoc(Document):
    note: str | None = None

    class Settings:
        use_state_management = True


class DropDoc(Document):
    note: str | None = None

    class Settings:
        use_state_management = True
        keep_nulls = False


async def test_mcp_18_clearing_a_field_follows_keep_nulls_and_missing_keys_read_back() -> (
    None
):
    async with scratch_database("mcp_nulls") as db:
        await init_on(db, KeepDoc, DropDoc, skip_indexes=True)
        box = LocalAssistant(db, ALL, models=[KeepDoc, DropDoc])
        for name in ("KeepDoc", "DropDoc"):
            added = await box.call(
                "change", _insert(name, {"note": "initial"})
            )
            assert added["ok"] is True, added
            (ident,) = added["ids"]
            cleared = await box.call(
                "change", _change(name, ident, set={"note": None})
            )
            assert cleared["ok"] is True, cleared
            await db[name].insert_one({"label": "raw"})
        kept = await _row(db, "KeepDoc", note={"$exists": True})
        assert kept["note"] is None
        assert (
            await db["DropDoc"].find_one({"note": {"$exists": True}}) is None
        )
        assert await db["DropDoc"].count_documents({}) == 2
        for name, model in (("KeepDoc", KeepDoc), ("DropDoc", DropDoc)):
            read = await box.call("query", _query(name))
            assert read["ok"] is True, read
            assert len(read["documents"]) == 2
            loaded = await model.find_all().to_list()
            assert len(loaded) == 2
            assert all(doc.note is None for doc in loaded)
