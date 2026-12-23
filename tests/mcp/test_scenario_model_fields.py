"""Scenarios of the MCP tools on links, aliases, extra fields and unknown field names."""

from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

import pytest
from pydantic import ConfigDict, Field
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie.fields import BackLink, Link
from tests.support.database import init_on, scratch_database
from tests.support.mcp import LocalAssistant, assert_refused

pytestmark = pytest.mark.scenario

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


def _object_change(
    collection: str, filter: dict[str, Any], **values: Any
) -> dict[str, Any]:
    return {
        "way": "object",
        "step": "change",
        "collection": collection,
        "filter": filter,
        "set": values,
    }


class Hidden(Document):
    name: str = ""


class AuthorUuid(Document):
    id: UUID = Field(default_factory=uuid4)
    name: str = ""


class AuthorOid(Document):
    name: str = ""
    books: list[BackLink[Book]] = Field(
        json_schema_extra={"original_field": "author_oid"},
        default_factory=list,
    )


class Book(Document):
    title: str = ""
    author_oid: Link[AuthorOid]
    author_uuid: Link[AuthorUuid]
    secret_ref: Link[Hidden] | None = None


async def test_mcp_29_links_are_described_masked_joined_and_written() -> None:
    async with scratch_database("mcp_links") as db:
        await init_on(
            db, Hidden, AuthorUuid, AuthorOid, Book, skip_indexes=True
        )
        box = LocalAssistant(
            db,
            "AuthorOid:view,query",
            "AuthorUuid:view,query",
            "Book:view,query,add",
            models=[Hidden, AuthorUuid, AuthorOid, Book],
        )
        book = await box.call("describe", {"topic": "models", "model": "Book"})
        assert book["links"]["author_oid"] == {
            "to": "AuthorOid",
            "kind": "DIRECT",
        }
        assert book["links"]["author_uuid"] == {
            "to": "AuthorUuid",
            "kind": "DIRECT",
        }
        assert book["links"]["secret_ref"] == {"to": None, "readable": False}
        fields = {f["name"]: f for f in book["fields"]}
        assert fields["secret_ref"]["type"] == "Link"
        assert "Hidden" not in str(book)
        author = await box.call(
            "describe", {"topic": "models", "model": "AuthorOid"}
        )
        assert author["links"]["books"] == {"to": "Book", "kind": "BACK_LIST"}
        oid = await AuthorOid(name="o").insert()
        uuid = await AuthorUuid(name="u").insert()
        added = await box.call(
            "change",
            _insert(
                "Book",
                {
                    "title": "t",
                    "author_oid": str(oid.id),
                    "author_uuid": str(uuid.id),
                },
            ),
        )
        assert added["ok"] is True, added
        joined = await box.call(
            "query",
            {
                "collection": "Book",
                "pipeline": [
                    {
                        "$lookup": {
                            "from": "AuthorOid",
                            "localField": "author_oid.$id",
                            "foreignField": "_id",
                            "as": "oid",
                        }
                    },
                    {
                        "$lookup": {
                            "from": "AuthorUuid",
                            "localField": "author_uuid.$id",
                            "foreignField": "_id",
                            "as": "uuid",
                        }
                    },
                ],
            },
        )
        assert joined["ok"] is True, joined
        (row,) = joined["documents"]
        assert [a["name"] for a in row["oid"]] == ["o"]
        assert [a["name"] for a in row["uuid"]] == ["u"]
        assert row["uuid"][0]["_id"] == str(uuid.id)
        stored = await db["Book"].find_one({})
        assert stored is not None
        assert stored["author_oid"].id == oid.id
        assert stored["author_uuid"].id.as_uuid() == uuid.id


class Aliased(Document):
    weight: int = Field(0, alias="w")
    internal_note: str = Field("", exclude=True)

    class Settings:
        use_state_management = True


async def test_mcp_30_an_alias_is_the_stored_name_and_an_excluded_field_writes_nothing() -> (
    None
):
    async with scratch_database("mcp_alias") as db:
        await init_on(db, Aliased, skip_indexes=True)
        box = LocalAssistant(db, ALL, models=[Aliased])
        page = await box.call(
            "describe", {"topic": "models", "model": "Aliased"}
        )
        fields = {f["name"]: f for f in page["fields"]}
        assert fields["weight"]["stored_as"] == "w"
        added = await box.call("change", _insert("Aliased", {"w": 5}))
        assert added["ok"] is True, added
        (ident,) = added["ids"]
        row = await db["Aliased"].find_one({})
        assert row is not None
        assert row["w"] == 5
        assert "weight" not in row
        by_name = await box.call(
            "change", _object_change("Aliased", {"_id": ident}, weight=9)
        )
        assert by_name["ok"] is True, by_name
        assert (await _row(db, "Aliased"))["w"] == 9
        by_alias = await box.call(
            "change", _object_change("Aliased", {"_id": ident}, w=12)
        )
        assert by_alias["ok"] is True, by_alias
        assert (await _row(db, "Aliased"))["w"] == 12
        silent = await box.call(
            "change",
            _object_change("Aliased", {"_id": ident}, internal_note="x"),
        )
        assert silent["ok"] is True, silent
        assert silent["affected"] == 0
        refused = await box.call(
            "change",
            {
                **_object_change("Aliased", {"_id": ident}, internal_note="x"),
                "expected_count": 1,
            },
        )
        assert refused["ok"] is False, refused
        assert refused["hint"]
        assert "0 of 1" in refused["error"]
        after = await db["Aliased"].find_one({})
        assert after is not None
        assert "internal_note" not in after
        assert after["w"] == 12


class OpenDoc(Document):
    model_config = ConfigDict(extra="allow")

    name: str = ""

    class Settings:
        use_state_management = True


class Order(Document):
    status: str = ""
    total: int = 0

    class Settings:
        name = "orders"


async def test_mcp_31_extra_fields_are_checked_and_unknown_names_are_warned_about() -> (
    None
):
    async with scratch_database("mcp_extra") as db:
        await init_on(db, OpenDoc, Order, skip_indexes=True)
        box = LocalAssistant(db, ALL, models=[OpenDoc, Order])
        added = await box.call("change", _insert("OpenDoc", {"name": "a"}))
        (ident,) = added["ids"]
        ok = await box.call(
            "change", _object_change("OpenDoc", {"_id": ident}, tag="v1")
        )
        assert ok["ok"] is True, ok
        assert (await _row(db, "OpenDoc"))["tag"] == "v1"
        for name in ("_priv", "$set", "a.b", "save", "delete"):
            refused = await box.call(
                "change",
                _object_change("OpenDoc", {"_id": ident}, **{name: 1}),
            )
            assert_refused(refused)
            assert name in refused["error"]
        stored = await db["OpenDoc"].find_one({})
        assert stored is not None
        assert stored["tag"] == "v1"
        for forbidden in ("_priv", "$set", "a.b", "save", "delete"):
            assert forbidden not in stored
        await db["orders"].insert_one({"status": "paid", "total": 1})
        misspelled = await box.call(
            "query",
            {
                "collection": "orders",
                "pipeline": [{"$match": {"staus": "paid"}}],
            },
        )
        assert misspelled["ok"] is True, misspelled
        assert any(
            "did you mean 'status'" in w for w in misspelled["warnings"]
        ), misspelled["warnings"]
        many = {f"unknown_{i}": 1 for i in range(105)}
        updated = await box.call(
            "change",
            {
                "way": "query",
                "step": "update",
                "collection": "orders",
                "filter": {"status": "paid"},
                "update": {"$set": many},
            },
        )
        assert updated["ok"] is True, updated
        text = " ".join(updated["warnings"])
        assert "... and 5 more unknown fields" in text
        assert text.count("unknown_") == 100
