"""Unique Frame + Sensitive[T] contract behaviors not covered in tests/frame/.

Plain reads, select, with_columns, group_by, First/Max/Push/Sum, Binary(6),
and Frame(Model) are covered in tests/frame/sensitive/. This module covers
the remaining docs/odm/sensitive.md and docs/frame/sensitive.md promises:
- Contrast between Document read (masked) and Frame read (plain) on the same row
- Filtering a Frame on a Sensitive field with plain and Sensitive values
- Leaving a Sensitive field out of select() omits the secret from the result
- Nested model Sensitive fields in a Frame return plain values
- Free-form dict[str, Any] holding a Sensitive value returns plain data in Frame
- Min, Avg, and Last accumulators on Sensitive fields"""

from typing import Any

import pytest
from pydantic import BaseModel

from beanie import Document, agg
from beanie.fields import Sensitive
from tests.support.database import init

pytestmark = pytest.mark.feature

MASK = "[redacted]"


class CardPart(BaseModel):
    number: Sensitive[str]


class Customer(Document):
    name: str
    email: Sensitive[str]
    score: Sensitive[int] = Sensitive(0)
    card: CardPart | None = None
    payload: dict[str, Any] = {}


async def test_document_masks_while_frame_returns_plain_value_for_same_row():
    async with init(Customer):
        await Customer(name="Ann", email="ann@example.com").insert()
        doc = await Customer.find_one(Customer.name == "Ann")
        rows = await Customer.find().frame().select("name", "email").to_list()

    assert doc is not None
    assert str(doc.email) == MASK
    assert len(rows) == 1
    assert rows[0]["name"] == "Ann"
    assert rows[0]["email"] == "ann@example.com"


async def test_frame_filter_accepts_plain_and_sensitive_values():
    async with init(Customer):
        await Customer(name="Ann", email="ann@example.com").insert()
        await Customer(name="Bob", email="bob@example.com").insert()

        by_plain = await (
            Customer.find(Customer.email == "ann@example.com")
            .frame()
            .select("name")
            .to_list()
        )
        by_wrapped = await (
            Customer.find(Customer.email == Sensitive[str]("bob@example.com"))
            .frame()
            .select("name")
            .to_list()
        )

    assert [row["name"] for row in by_plain] == ["Ann"]
    assert [row["name"] for row in by_wrapped] == ["Bob"]


async def test_omitting_sensitive_field_from_select_keeps_secret_out():
    async with init(Customer):
        await Customer(name="Ann", email="secret-ann@example.com").insert()
        rows = await Customer.find().frame().select("name").to_list()

    assert len(rows) == 1
    assert rows[0]["name"] == "Ann"
    assert "email" not in rows[0]
    assert "secret-ann@example.com" not in str(rows)


async def test_nested_sensitive_field_is_plain_in_frame():
    async with init(Customer):
        await Customer(
            name="Ann",
            email="ann@example.com",
            card=CardPart(number="4111-1111"),
        ).insert()
        rows = await Customer.find().frame().select("card").to_list()

    assert len(rows) == 1
    assert rows[0]["card"] == {"number": "4111-1111"}
    assert MASK not in str(rows)


async def test_free_form_dict_with_sensitive_value_is_plain_in_frame():
    async with init(Customer):
        await Customer(
            name="Ann",
            email="ann@example.com",
            payload={"token": Sensitive("tok-plain-in-frame"), "plan": "pro"},
        ).insert()
        rows = await Customer.find().frame().select("payload").to_list()

    assert len(rows) == 1
    assert rows[0]["payload"] == {
        "token": "tok-plain-in-frame",
        "plan": "pro",
    }


async def test_min_avg_and_last_accumulators_compute_on_sensitive_fields():
    async with init(Customer):
        await Customer(name="team", email="a@example.com", score=10).insert()
        await Customer(name="team", email="b@example.com", score=30).insert()
        rows = await (
            Customer.find()
            .frame()
            .sort("email")
            .group_by("name")
            .agg(
                lowest=agg.Min(Customer.score),
                average=agg.Avg(Customer.score),
                latest_email=agg.Last(Customer.email),
            )
            .to_list()
        )

    assert len(rows) == 1
    assert rows[0]["lowest"] == 10
    assert rows[0]["average"] == 20.0
    assert rows[0]["latest_email"] == "b@example.com"
