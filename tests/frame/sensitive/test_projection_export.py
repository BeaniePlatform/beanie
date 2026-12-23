"""`Frame(..., projection_model=...)` with `Sensitive[T]` fields exports
cleanly via `to_arrow()`, `to_pandas()`, and `to_polars()` with the revealed
plain values (matching `docs/frame/sensitive.md`: a Frame does not hide
`Sensitive` fields)."""

import pandas as pd
import polars as pl
import pyarrow as pa
import pytest
from pydantic import BaseModel

from beanie import Document
from beanie.fields import BeanieObjectId, Sensitive
from beanie.queries import Frame
from tests.support.database import init

pytestmark = pytest.mark.feature


class ContactPart(BaseModel):
    phone: Sensitive[str]


class CustomerRecord(Document):
    name: str
    email: Sensitive[str]
    age: Sensitive[int] | None = None
    contact: ContactPart
    tags: list[Sensitive[str]]
    notes: dict[str, Sensitive[str]]
    codes: tuple[Sensitive[str], ...]
    token_id: Sensitive[BeanieObjectId]


class CustomerProjection(BaseModel):
    name: str
    email: Sensitive[str]
    age: Sensitive[int] | None = None
    contact: ContactPart
    tags: list[Sensitive[str]]
    notes: dict[str, Sensitive[str]]
    codes: tuple[Sensitive[str], ...]
    token_id: Sensitive[BeanieObjectId]


@pytest.fixture
async def database():
    async with init(CustomerRecord) as database:
        yield database


async def seed_customers() -> tuple[BeanieObjectId, BeanieObjectId]:
    first_token = BeanieObjectId()
    second_token = BeanieObjectId()
    await CustomerRecord(
        name="Ann",
        email="ann@example.com",
        age=30,
        contact=ContactPart(phone="+1-555-0100"),
        tags=["vip", "early"],
        notes={"tier": "gold"},
        codes=("a1", "a2"),
        token_id=first_token,
    ).insert()
    await CustomerRecord(
        name="Bob",
        email="bob@example.com",
        age=None,
        contact=ContactPart(phone="+1-555-0101"),
        tags=[],
        notes={"tier": "silver"},
        codes=("b1",),
        token_id=second_token,
    ).insert()
    return first_token, second_token


async def test_projection_with_sensitive_exports_to_arrow(database):
    first_token, second_token = await seed_customers()
    table = (
        await Frame(CustomerRecord, projection_model=CustomerProjection)
        .sort("name")
        .to_arrow()
    )
    assert isinstance(table, pa.Table)
    emails = table["email"].to_pylist()
    assert emails == ["ann@example.com", "bob@example.com"]
    assert all(type(value) is str for value in emails)
    assert table["age"].to_pylist() == [30, None]
    assert table["contact"].to_pylist() == [
        {"phone": "+1-555-0100"},
        {"phone": "+1-555-0101"},
    ]
    assert table["tags"].to_pylist() == [["vip", "early"], []]
    assert table["notes"].to_pylist() == [{"tier": "gold"}, {"tier": "silver"}]
    assert table["codes"].to_pylist() == [["a1", "a2"], ["b1"]]
    assert table["token_id"].to_pylist() == [
        str(first_token),
        str(second_token),
    ]


async def test_projection_with_sensitive_exports_to_pandas(database):
    first_token, second_token = await seed_customers()
    table = (
        await Frame(CustomerRecord, projection_model=CustomerProjection)
        .sort("name")
        .to_pandas()
    )
    assert isinstance(table, pd.DataFrame)
    emails = table["email"].tolist()
    assert emails == ["ann@example.com", "bob@example.com"]
    assert all(type(value) is str for value in emails)
    assert table["age"].iloc[0] == 30
    assert not isinstance(table["age"].iloc[0], Sensitive)
    assert pd.isna(table["age"].iloc[1])
    contacts = table["contact"].tolist()
    assert contacts == [
        {"phone": "+1-555-0100"},
        {"phone": "+1-555-0101"},
    ]
    assert all(type(entry["phone"]) is str for entry in contacts)
    tags = table["tags"].tolist()
    assert tags == [["vip", "early"], []]
    assert all(type(tag) is str for row in tags for tag in row)
    notes = table["notes"].tolist()
    assert notes == [{"tier": "gold"}, {"tier": "silver"}]
    assert all(type(value) is str for row in notes for value in row.values())
    codes = table["codes"].tolist()
    assert codes == [["a1", "a2"], ["b1"]]
    assert all(type(code) is str for row in codes for code in row)
    token_ids = table["token_id"].tolist()
    assert token_ids == [str(first_token), str(second_token)]
    assert all(type(value) is str for value in token_ids)


async def test_projection_with_sensitive_exports_to_polars(database):
    first_token, second_token = await seed_customers()
    table = (
        await Frame(CustomerRecord, projection_model=CustomerProjection)
        .sort("name")
        .to_polars()
    )
    assert isinstance(table, pl.DataFrame)
    emails = table["email"].to_list()
    assert emails == ["ann@example.com", "bob@example.com"]
    assert all(type(value) is str for value in emails)
    assert table["age"].to_list() == [30, None]
    assert table["contact"].to_list() == [
        {"phone": "+1-555-0100"},
        {"phone": "+1-555-0101"},
    ]
    assert table["tags"].to_list() == [["vip", "early"], []]
    assert table["notes"].to_list() == [{"tier": "gold"}, {"tier": "silver"}]
    assert table["codes"].to_list() == [["a1", "a2"], ["b1"]]
    assert table["token_id"].to_list() == [str(first_token), str(second_token)]
