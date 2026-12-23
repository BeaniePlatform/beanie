"""A document with an id that the caller gives is inserted and read back by
`get` and by `find` for every kind of id the database stores."""

from datetime import datetime
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from bson import ObjectId

from beanie import Document
from beanie.fields import PydanticObjectId
from tests.support.database import init, server_dsn

pytestmark = pytest.mark.feature


class Price(Document):
    id: Decimal
    label: str = "x"


class Seat(Document):
    id: int
    label: str = "x"


class Tag(Document):
    id: str
    label: str = "x"


class Blob(Document):
    id: bytes
    label: str = "x"


class Moment(Document):
    id: datetime
    label: str = "x"


class Ticket(Document):
    id: UUID
    label: str = "x"


class Pointer(Document):
    id: PydanticObjectId
    label: str = "x"


ID_VALUES = [
    (Price, Decimal("1.5")),
    (Seat, 2**40),
    (Tag, "a-tag"),
    (Blob, b"\x00\x01bytes"),
    (Moment, datetime(2026, 12, 11, 10, 30, 15, 123000)),
    (Ticket, uuid4()),
    (Pointer, ObjectId()),
]


@pytest.mark.parametrize(
    "model, value", ID_VALUES, ids=[model.__name__ for model, _ in ID_VALUES]
)
async def test_the_given_id_is_stored_and_read_back(model, value):
    async with init(model):
        document = await model(id=value).insert()

        assert document.id == value
        assert (await model.get(value)).id == value
        assert [row.id for row in await model.find().to_list()] == [value]


@pytest.mark.parametrize(
    "option", ["appName=default", "uuidRepresentation=standard"]
)
async def test_a_uuid_id_is_inserted_on_both_kinds_of_client(
    monkeypatch, option
):
    dsn = server_dsn()
    monkeypatch.setenv(
        "MONGODB_DSN", f"{dsn}{'&' if '?' in dsn else '/?'}{option}"
    )
    value = uuid4()
    async with init(Ticket):
        await Ticket(id=value).insert()

        assert (await Ticket.get(value)).id == value
        assert (await Ticket.find_one(Ticket.id == value)).label == "x"
