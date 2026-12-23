"""New, Copy and Edit work for a model with any `_id` type and for a model with a Decimal field."""

from __future__ import annotations

import itertools
from collections.abc import Callable
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import httpx2
import pytest
from bson import Decimal128, ObjectId
from pydantic import Field
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._codec.ids import id_text
from tests.support.admin_flow import add_document, edit_inline
from tests.support.database import init_on

pytestmark = pytest.mark.feature

_COUNTER = itertools.count(1000)


class UuidRow(Document):
    id: UUID = Field(default_factory=uuid4)
    name: str

    class Settings:
        name = "typed_uuid"


class IntRow(Document):
    id: int = Field(default_factory=lambda: next(_COUNTER))
    name: str

    class Settings:
        name = "typed_int"


class StrRow(Document):
    id: str = Field(default_factory=lambda: uuid4().hex[:10])
    name: str

    class Settings:
        name = "typed_str"


class ObjectRow(Document):
    name: str

    class Settings:
        name = "typed_object"


class Invoice(Document):
    name: str
    price: Decimal

    class Settings:
        name = "typed_invoices"
        use_state_management = True


MODELS: tuple[type[Document], ...] = (
    UuidRow,
    IntRow,
    StrRow,
    ObjectRow,
    Invoice,
)
ID_TYPES: dict[str, type] = {
    "typed_uuid": UUID,
    "typed_int": int,
    "typed_str": str,
    "typed_object": ObjectId,
}


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    await init_on(scratch_db, *MODELS, skip_indexes=True)
    return MODELS


@pytest.mark.parametrize("collection", ID_TYPES)
async def test_a_new_document_gets_the_id_its_model_makes(
    make_client: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
    collection: str,
) -> None:
    client = await make_client()
    await add_document(client, collection, '{"name": "first"}')
    (row,) = [d async for d in scratch_db[collection].find()]
    assert row["name"] == "first"
    expected = ID_TYPES[collection]
    if expected is UUID:
        assert row["_id"].subtype == 4
    else:
        assert isinstance(row["_id"], expected)


@pytest.mark.parametrize("collection", ID_TYPES)
async def test_a_copy_is_saved_as_a_new_document_with_its_own_id(
    make_client: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
    collection: str,
) -> None:
    client = await make_client()
    await add_document(client, collection, '{"name": "original"}')
    (first,) = [d async for d in scratch_db[collection].find()]
    page = await client.get(
        f"/c/{collection}/new?copy={id_text(first['_id'])}"
    )
    assert page.status_code == 200
    assert "original" in page.text
    await add_document(client, collection, '{"name": "original"}')
    assert await scratch_db[collection].count_documents({}) == 2


@pytest.mark.parametrize("collection", ID_TYPES)
async def test_an_id_given_in_a_new_document_is_kept(
    make_client: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
    collection: str,
) -> None:
    client = await make_client()
    given = {
        "typed_uuid": '{"_id": "00000000-0000-0000-0000-00000000004d", "name": "a"}',
        "typed_int": '{"_id": 7, "name": "a"}',
        "typed_str": '{"_id": "mine", "name": "a"}',
        "typed_object": '{"_id": "507f1f77bcf86cd799439011", "name": "a"}',
    }[collection]
    await add_document(client, collection, given)
    (row,) = [d async for d in scratch_db[collection].find()]
    kept = {
        "typed_int": 7,
        "typed_str": "mine",
        "typed_object": ObjectId("507f1f77bcf86cd799439011"),
    }
    if collection in kept:
        assert row["_id"] == kept[collection]
    else:
        assert row["_id"].as_uuid() == UUID(int=77)


async def test_a_document_with_a_decimal_is_added_edited_and_copied(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    await add_document(
        client,
        "typed_invoices",
        '{"name": "a", "price": {"$numberDecimal": "12.50"}}',
    )
    row = await scratch_db["typed_invoices"].find_one()
    assert row is not None
    assert row["price"] == Decimal128("12.50")
    saved = await edit_inline(
        client, "typed_invoices", row["_id"], {"name": "renamed"}
    )
    assert saved["status"] == "saved", saved
    after = await scratch_db["typed_invoices"].find_one()
    assert after is not None
    assert after["name"] == "renamed"
    assert after["price"] == Decimal128("12.50")
    copy: httpx2.Response = await client.get(
        f"/c/typed_invoices/new?copy={row['_id']}"
    )
    assert copy.status_code == 200
    await add_document(
        client,
        "typed_invoices",
        '{"name": "copy", "price": {"$numberDecimal": "12.50"}}',
    )
    assert await scratch_db["typed_invoices"].count_documents({}) == 2
