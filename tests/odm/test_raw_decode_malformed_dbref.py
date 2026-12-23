"""Raw BSON decoding of stored free-form dicts with malformed DBRef-like keys.

A stored subdocument containing ``$ref`` with a non-string value (or ``$db``
with a non-string value) is not a valid DBRef and must decode cleanly as a
plain ``dict`` across all async and sync read paths (including projections and
aggregations), without breaking legitimate ``DBRef`` / ``Link`` decoding,
native decoding of ``BeanieObjectId`` / ``Decimal``, or leaking bare
``TypeError``.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import bson
import pytest
from bson import DBRef, ObjectId
from bson.raw_bson import RawBSONDocument
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from pymongo import AsyncMongoClient

from beanie import Document
from beanie._odm.utils.raw_decode import decoder_for
from beanie.fields import BeanieObjectId, Link
from beanie.queries import OnError, ReadResult, RowError
from beanie.sync import run, stop
from tests.support.database import (
    init,
    init_on,
    server_dsn,
    unique_database_name,
)

pytestmark = pytest.mark.feature


class CatalogEntry(Document):
    name: str
    meta: dict[str, Any]
    tags: list[Any] = Field(default_factory=list)
    amount: Decimal = Decimal("0.00")


class CatalogMetaProjection(BaseModel):
    id: BeanieObjectId = Field(alias="_id")
    name: str
    meta: dict[str, Any]
    amount: Decimal = Decimal("0.00")


class ExtraPayloadPart(BaseModel):
    model_config = ConfigDict(extra="allow")
    label: str = "extra"


class FlexibleEntry(Document):
    name: str
    payload: Any = None
    extra_part: ExtraPayloadPart | None = None


class LinkedTarget(Document):
    label: str


class LinkedEntry(Document):
    name: str
    target: Link[LinkedTarget] | None = None
    meta: dict[str, Any] = Field(default_factory=dict)


@pytest.fixture
async def database():
    async with init(
        CatalogEntry, FlexibleEntry, LinkedTarget, LinkedEntry
    ) as database:
        yield database


async def test_malformed_dbref_dicts_decode_cleanly_across_all_async_read_paths(
    database,
) -> None:
    cases: list[tuple[str, dict[str, Any], list[Any]]] = [
        ("01-int-ref", {"$ref": 5, "$id": 1}, []),
        ("02-none-ref", {"$ref": None, "$id": 1}, []),
        ("03-float-ref", {"$ref": 1.5, "$id": 1}, []),
        ("04-bool-ref", {"$ref": True, "$id": 1}, []),
        ("05-list-ref", {"$ref": [1, 2], "$id": 1}, []),
        ("06-dict-ref", {"$ref": {"nested": "k"}, "$id": 1}, []),
        ("07-int-db", {"$ref": "items", "$id": 1, "$db": 99}, []),
        ("08-bool-db", {"$ref": "items", "$id": 1, "$db": True}, []),
        ("09-list-db", {"$ref": "items", "$id": 1, "$db": ["a"]}, []),
        ("10-dict-db", {"$ref": "items", "$id": 1, "$db": {"k": "v"}}, []),
        (
            "11-non-str-ref-with-str-db",
            {"$ref": 5, "$id": 1, "$db": "other_db"},
            [],
        ),
        ("12-lone-non-str-ref", {"$ref": 5}, []),
        ("13-lone-str-ref", {"$ref": "items"}, []),
        ("14-lone-id", {"$id": 1}, []),
        (
            "15-extra-key-non-str-ref",
            {"$ref": 5, "$id": 1, "extra": "value"},
            [],
        ),
        (
            "16-nested-in-dict-and-list",
            {
                "outer": {"$ref": 5, "$id": 1},
                "deep": {"$ref": "items", "$id": 1, "$db": 99},
            },
            [
                {"$ref": 5, "$id": 1},
                {"$ref": None, "$id": 2},
                {"$ref": 1.5, "$id": 3},
                {"$ref": "items", "$id": 4, "$db": 99},
            ],
        ),
    ]

    inserted: list[CatalogEntry] = []
    for name, meta, tags in cases:
        doc = await CatalogEntry(
            name=name, meta=meta, tags=tags, amount=Decimal("12.34")
        ).insert()
        inserted.append(doc)

    expected_by_name = {name: (meta, tags) for name, meta, tags in cases}

    # 1. find().to_list()
    all_docs = await CatalogEntry.find().sort("name").to_list()
    assert len(all_docs) == len(cases)
    for doc in all_docs:
        expected_meta, expected_tags = expected_by_name[doc.name]
        assert type(doc.meta) is dict
        assert doc.meta == expected_meta
        assert doc.tags == expected_tags
        assert doc.amount == Decimal("12.34")

    # 2. async for
    iterated: list[CatalogEntry] = []
    async for doc in CatalogEntry.find().sort("name"):
        iterated.append(doc)
    assert [doc.name for doc in iterated] == [doc.name for doc in all_docs]
    for doc in iterated:
        expected_meta, expected_tags = expected_by_name[doc.name]
        assert type(doc.meta) is dict
        assert doc.meta == expected_meta
        assert doc.tags == expected_tags

    # 3. find_all().to_list()
    found_all = await CatalogEntry.find_all().sort("name").to_list()
    assert [doc.name for doc in found_all] == [doc.name for doc in all_docs]

    # 4. find_one() and first_or_none()
    for name, expected_meta, expected_tags in cases:
        one = await CatalogEntry.find_one({"name": name})
        assert one is not None
        assert type(one.meta) is dict
        assert one.meta == expected_meta
        assert one.tags == expected_tags

        first = await CatalogEntry.find({"name": name}).first_or_none()
        assert first is not None
        assert type(first.meta) is dict
        assert first.meta == expected_meta

    # 5. get() and refresh()
    for doc in inserted:
        fetched = await CatalogEntry.get(doc.id)
        assert fetched is not None
        expected_meta, expected_tags = expected_by_name[doc.name]
        assert type(fetched.meta) is dict
        assert fetched.meta == expected_meta
        assert fetched.tags == expected_tags

        await fetched.refresh()
        assert type(fetched.meta) is dict
        assert fetched.meta == expected_meta

    # 6. find(..., on_error=OnError.COLLECT)
    collected = (
        await CatalogEntry.find(on_error=OnError.COLLECT)
        .sort("name")
        .to_list()
    )
    assert isinstance(collected, ReadResult)
    assert collected.errors == []
    assert [doc.name for doc in collected.documents] == [
        doc.name for doc in all_docs
    ]
    for doc in collected.documents:
        expected_meta, expected_tags = expected_by_name[doc.name]
        assert type(doc.meta) is dict
        assert doc.meta == expected_meta
        assert doc.tags == expected_tags

    # 7. find(..., projection_model=...) and aggregate(..., projection_model=...)
    projected = (
        await CatalogEntry.find(projection_model=CatalogMetaProjection)
        .sort("name")
        .to_list()
    )
    assert [row.name for row in projected] == [doc.name for doc in all_docs]
    for row in projected:
        expected_meta, _ = expected_by_name[row.name]
        assert type(row.meta) is dict
        assert row.meta == expected_meta
        assert row.amount == Decimal("12.34")

    aggregated = await CatalogEntry.aggregate(
        [{"$sort": {"name": 1}}],
        projection_model=CatalogMetaProjection,
    ).to_list()
    assert [row.name for row in aggregated] == [doc.name for doc in all_docs]
    for row in aggregated:
        expected_meta, _ = expected_by_name[row.name]
        assert type(row.meta) is dict
        assert row.meta == expected_meta
        assert row.amount == Decimal("12.34")


async def test_malformed_dbref_in_any_field_and_extra_allow_embedded_model(
    database,
) -> None:
    entry = await FlexibleEntry(
        name="flex",
        payload={"$ref": 5, "$id": 1},
        extra_part=ExtraPayloadPart.model_validate(
            {
                "label": "extra",
                "extra_ref": {"$ref": None, "$id": 2},
                "extra_db": {"$ref": "items", "$id": 3, "$db": 99},
            }
        ),
    ).insert()

    fetched = await FlexibleEntry.get(entry.id)
    assert fetched is not None
    assert type(fetched.payload) is dict
    assert fetched.payload == {"$ref": 5, "$id": 1}
    assert fetched.extra_part is not None
    extra = fetched.extra_part.model_extra or {}
    assert extra["extra_ref"] == {"$ref": None, "$id": 2}
    assert extra["extra_db"] == {"$ref": "items", "$id": 3, "$db": 99}

    listed = await FlexibleEntry.find().to_list()
    assert len(listed) == 1
    assert listed[0].payload == {"$ref": 5, "$id": 1}


async def test_on_error_collect_isolates_invalid_row_alongside_malformed_dbref_rows(
    database,
) -> None:
    valid = await CatalogEntry(
        name="valid-malformed-ref", meta={"$ref": 5, "$id": 1}
    ).insert()
    bad_id = ObjectId()
    await CatalogEntry.get_pymongo_collection().insert_one(
        {"_id": bad_id, "meta": {"$ref": 5, "$id": 1}}
    )

    result = await CatalogEntry.find(on_error=OnError.COLLECT).to_list()
    assert isinstance(result, ReadResult)
    assert len(result.documents) == 1
    assert result.documents[0].id == valid.id
    assert result.documents[0].meta == {"$ref": 5, "$id": 1}
    assert len(result.errors) == 1
    row_err = result.errors[0]
    assert isinstance(row_err, RowError)
    assert row_err.id == bad_id
    assert isinstance(row_err.error, ValidationError)
    assert ".raw()" in row_err.hint
    assert "CatalogEntry" in row_err.hint


async def test_legitimate_link_and_dbref_continue_to_decode_as_dbref_alongside_malformed_dicts(
    database,
) -> None:
    target = await LinkedTarget(label="real-target").insert()
    ref_oid = ObjectId()
    entry_with_link = await LinkedEntry(
        name="a-linked",
        target=Link(target.to_ref(), LinkedTarget),
        meta={"$ref": 5, "$id": 1},
    ).insert()
    entry_with_dbrefs = await LinkedEntry(
        name="b-dbrefs",
        meta={
            "plain_ref": DBRef("items", ref_oid),
            "db_ref": DBRef("items", 1, "other_db"),
            "not_a_ref": {"$ref": "items", "$id": 1, "$db": 99},
        },
    ).insert()

    listed = await LinkedEntry.find().sort("name").to_list()
    assert len(listed) == 2

    first_row, second_row = listed
    assert first_row.id == entry_with_link.id
    assert first_row.target is not None
    assert isinstance(first_row.target, Link)
    assert first_row.target.ref.id == target.id
    assert type(first_row.meta) is dict
    assert first_row.meta == {"$ref": 5, "$id": 1}

    assert second_row.id == entry_with_dbrefs.id
    assert isinstance(second_row.meta["plain_ref"], DBRef)
    assert second_row.meta["plain_ref"] == DBRef("items", ref_oid)
    assert isinstance(second_row.meta["db_ref"], DBRef)
    assert second_row.meta["db_ref"] == DBRef("items", 1, "other_db")
    assert type(second_row.meta["not_a_ref"]) is dict
    assert second_row.meta["not_a_ref"] == {
        "$ref": "items",
        "$id": 1,
        "$db": 99,
    }

    fetched = await LinkedEntry.find(
        {"name": "a-linked"}, fetch_links=True
    ).to_list()
    assert len(fetched) == 1
    assert isinstance(fetched[0].target, LinkedTarget)
    assert fetched[0].target.label == "real-target"
    assert fetched[0].meta == {"$ref": 5, "$id": 1}


async def _connect_sync_catalog(db_name: str) -> AsyncMongoClient[Any]:
    client: AsyncMongoClient[Any] = AsyncMongoClient(server_dsn())
    await init_on(client[db_name], CatalogEntry)
    return client


def test_sync_document_reads_handle_malformed_dbref_dicts() -> None:
    db_name = unique_database_name("raw_decode_sync")
    client: AsyncMongoClient[Any] | None = None
    try:
        client = run(_connect_sync_catalog(db_name))
        inserted = run(
            CatalogEntry(
                name="sync-malformed",
                meta={"$ref": 5, "$id": 1},
                tags=[
                    {"$ref": None, "$id": 2},
                    {"$ref": "items", "$id": 3, "$db": 99},
                ],
            ).insert()
        )

        listed = run(CatalogEntry.find().to_list())
        assert len(listed) == 1
        assert type(listed[0].meta) is dict
        assert listed[0].meta == {"$ref": 5, "$id": 1}
        assert listed[0].tags == [
            {"$ref": None, "$id": 2},
            {"$ref": "items", "$id": 3, "$db": 99},
        ]

        found_one = run(CatalogEntry.find_one({"name": "sync-malformed"}))
        assert found_one is not None
        assert found_one.meta == {"$ref": 5, "$id": 1}

        got = run(CatalogEntry.get(inserted.id))
        assert got is not None
        assert got.meta == {"$ref": 5, "$id": 1}

        collected = run(CatalogEntry.find(on_error=OnError.COLLECT).to_list())
        assert isinstance(collected, ReadResult)
        assert collected.errors == []
        assert len(collected.documents) == 1
        assert collected.documents[0].meta == {"$ref": 5, "$id": 1}
    finally:
        if client is not None:
            try:
                run(client.drop_database(db_name))
            finally:
                run(client.close())
                stop()


def test_raw_decoder_preserves_native_decoding_and_handles_malformed_dbref() -> (
    None
):
    decoder = decoder_for(CatalogEntry)
    assert decoder is not None

    # Normal row: native decoder builds BeanieObjectId and Decimal directly
    # (a hollow implementation that always calls bson.decode would return
    # plain bson.ObjectId and bson.Decimal128 here).
    raw_normal = RawBSONDocument(
        bson.encode(
            {
                "_id": ObjectId(),
                "name": "native",
                "amount": bson.Decimal128("19.99"),
                "meta": {"kind": "plain"},
            }
        )
    )
    decoded_normal = decoder(raw_normal)
    assert type(decoded_normal["_id"]) is BeanieObjectId
    assert type(decoded_normal["amount"]) is Decimal
    assert decoded_normal["amount"] == Decimal("19.99")

    # Valid DBRef row: native decoder still runs and builds DBRef + native types
    ref_oid = ObjectId()
    raw_valid_dbref = RawBSONDocument(
        bson.encode(
            {
                "_id": ObjectId(),
                "name": "valid-ref",
                "amount": bson.Decimal128("4.50"),
                "meta": DBRef("items", ref_oid),
            }
        )
    )
    decoded_valid_dbref = decoder(raw_valid_dbref)
    assert type(decoded_valid_dbref["_id"]) is BeanieObjectId
    assert type(decoded_valid_dbref["amount"]) is Decimal
    assert isinstance(decoded_valid_dbref["meta"], DBRef)
    assert decoded_valid_dbref["meta"] == DBRef("items", ref_oid)

    # Malformed DBRef row: decodes cleanly as plain dict without bare TypeError
    raw_malformed = RawBSONDocument(
        bson.encode(
            {
                "_id": ObjectId(),
                "name": "malformed",
                "amount": bson.Decimal128("7.25"),
                "meta": {"$ref": 5, "$id": 1},
            }
        )
    )
    decoded_malformed = decoder(raw_malformed)
    assert type(decoded_malformed["meta"]) is dict
    assert decoded_malformed["meta"] == {"$ref": 5, "$id": 1}
