"""docs/odm/defining-a-document.md: the examples of the page, with the results
that the page promises."""

import datetime
import uuid
from decimal import Decimal
from typing import Annotated

import pymongo
import pytest
from bson import Decimal128, ObjectId
from pydantic import BaseModel, Field, ValidationError, field_validator
from pymongo import IndexModel
from pymongo.errors import DuplicateKeyError

from beanie import Document
from beanie.exceptions import StoredDataError
from beanie.fields import Indexed, PydanticObjectId


class DpAddress(BaseModel):
    city: str


class DpUser(Document):
    email: Annotated[str, Indexed(unique=True)]
    nick: Annotated[str, Indexed()] = ""
    name: str
    age: int | None = None
    address: DpAddress | None = None

    @field_validator("name")
    @classmethod
    def strip_name(cls, value: str) -> str:
        return value.strip()

    class Settings:
        name = "doc_dp_people"


class DpEvent(Document):
    id: uuid.UUID = Field(default_factory=uuid.uuid4)
    title: str

    class Settings:
        name = "doc_dp_event"


class DpSparse(Document):
    name: str
    age: int | None = None

    class Settings:
        name = "doc_dp_sparse"
        keep_nulls = False
        indexes = [
            IndexModel(
                [("name", pymongo.ASCENDING), ("age", pymongo.DESCENDING)],
                name="name_age",
            )
        ]


class DpTypes(Document):
    raw: bytes = b""
    day: datetime.date | None = None
    at: datetime.time | None = None
    span: datetime.timedelta | None = None
    money: Decimal = Decimal("0")
    ref: PydanticObjectId | None = None

    class Settings:
        name = "doc_dp_types"


class DpPrice(Document):
    p: Decimal

    class Settings:
        name = "doc_dp_price"


class DpPriceAnyNumber(Document):
    p: Decimal = Field(allow_inf_nan=True)

    class Settings:
        name = "doc_dp_price_any_number"


@pytest.fixture
async def world(fresh):
    return await fresh(
        DpUser, DpEvent, DpSparse, DpTypes, DpPrice, DpPriceAnyNumber
    )


async def test_a_nested_model_is_stored_inside_the_document(world):
    user = await DpUser(
        email="a@b.c", name="Ann", address=DpAddress(city="Oslo")
    ).insert()
    stored = await DpUser.get_pymongo_collection().find_one({"_id": user.id})
    assert stored["address"] == {"city": "Oslo"}


def test_a_validator_works_as_in_pydantic(world):
    assert DpUser(email="a@b.c", name="  Ann ").name == "Ann"
    with pytest.raises(ValidationError):
        DpUser(email="a@b.c")


async def test_the_id_is_none_until_the_document_is_saved(world):
    user = DpUser(email="a@b.c", name="Ann")
    assert user.id is None
    await user.insert()
    assert isinstance(user.id, ObjectId)


async def test_another_id_type_with_a_default(world):
    event = DpEvent(title="t")
    assert isinstance(event.id, uuid.UUID)
    first = event.id
    await event.insert()
    assert (await DpEvent.get(first)).title == "t"


async def test_a_unique_index_raises_duplicate_key_error(world):
    await DpUser(email="a@b.c", name="Ann").insert()
    with pytest.raises(DuplicateKeyError):
        await DpUser(email="a@b.c", name="Bob").insert()


async def test_both_spellings_of_indexed_create_an_index(world):
    info = await DpUser.get_pymongo_collection().index_information()
    keys = [tuple(index["key"]) for index in info.values()]
    assert (("email", 1),) in keys
    assert (("nick", 1),) in keys
    assert info["email_1"]["unique"] is True
    assert "unique" not in info["nick_1"]


async def test_settings_name_indexes_and_keep_nulls(world):
    assert DpUser.beanie_model.collection_name == "doc_dp_people"
    info = await DpSparse.get_pymongo_collection().index_information()
    assert info["name_age"]["key"] == [("name", 1), ("age", -1)]
    doc = await DpSparse(name="n").insert()
    stored = await DpSparse.get_pymongo_collection().find_one({"_id": doc.id})
    assert "age" not in stored


async def test_types_are_stored_the_way_the_page_says(world):
    ref = ObjectId()
    doc = await DpTypes(
        raw=b"ab",
        day=datetime.date(2026, 11, 28),
        at=datetime.time(9, 30),
        span=datetime.timedelta(seconds=90),
        money=Decimal("1.25"),
        ref=ref,
    ).insert()
    stored = await DpTypes.get_pymongo_collection().find_one({"_id": doc.id})
    assert bytes(stored["raw"]) == b"ab"
    assert stored["day"] == datetime.datetime(2026, 11, 28)
    assert stored["at"] == "09:30:00"
    assert stored["span"] == pytest.approx(90.0)
    assert isinstance(stored["money"], Decimal128)
    assert stored["ref"] == ref
    loaded = await DpTypes.get(doc.id)
    assert loaded.day == datetime.date(2026, 11, 28)
    assert loaded.at == datetime.time(9, 30)
    assert loaded.span == datetime.timedelta(seconds=90)
    assert loaded.money == Decimal("1.25")


def test_an_object_id_field_takes_24_hex_digits_in_any_case(world):
    text = "6b0a72417313b39e0a400a32"
    assert DpTypes(ref=text).ref == ObjectId(text)
    assert DpTypes(ref=text.upper()).ref == ObjectId(text)
    with pytest.raises(ValidationError):
        DpTypes(ref="nope")


async def test_nan_and_infinity_are_read_with_allow_inf_nan(world):
    """The example of the page: `Field(allow_inf_nan=True)` reads NaN and
    Infinity; without it Beanie answers with `StoredDataError`."""
    stored = [
        Decimal128("1.5"),
        Decimal128("NaN"),
        Decimal128("-Infinity"),
        Decimal128("Infinity"),
    ]
    for model in (DpPrice, DpPriceAnyNumber):
        await model.get_pymongo_collection().insert_many(
            [{"p": value} for value in stored]
        )
    rows = await DpPriceAnyNumber.find_all().sort("_id").to_list()
    prices = [row.p for row in rows]
    assert prices[0] == Decimal("1.5")
    assert prices[1].is_nan()
    assert prices[2] == Decimal("-Infinity")
    assert prices[3] == Decimal("Infinity")

    with pytest.raises(StoredDataError) as caught:
        await DpPrice.find_all().to_list()
    assert "doc_dp_price" in str(caught.value)
    assert "p (finite_number)" in str(caught.value)
    assert "_id" in str(caught.value)


def test_a_binary_field_in_a_fastapi_route_goes_out_and_comes_back():
    """The FastAPI example of the page (BEANI-2239)."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from pydantic import BaseModel

    from beanie.fields import BsonBinary

    app = FastAPI()

    class Blob(BaseModel):
        data: BsonBinary

    @app.get("/blob", response_model=Blob)
    def read_blob():
        return Blob(data=b"\xff\xfe")

    @app.post("/blob")
    def write_blob(blob: Blob):
        return {"size": len(blob.data)}

    client = TestClient(app)
    sent = client.get("/blob")
    assert sent.json() == {"data": "//4="}
    assert client.post("/blob", json=sent.json()).json() == {"size": 2}
    assert (
        client.post("/blob", json={"data": "not base64!"}).status_code == 422
    )
    schema = client.get("/openapi.json").json()["components"]["schemas"]
    assert schema["Blob"]["properties"]["data"]["format"] == "base64"
