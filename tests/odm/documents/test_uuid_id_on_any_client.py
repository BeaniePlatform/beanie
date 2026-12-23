"""A `uuid.UUID` id with `default_factory=uuid.uuid4` works on a client with
the default `uuidRepresentation` and on one made with
`uuidRepresentation="standard"`: insert, get, query by id, save, delete; the
stored `_id` is Binary subtype 4."""

from uuid import UUID, uuid4

import pytest
from bson import Binary, CodecOptions
from bson.binary import UuidRepresentation
from pydantic import Field

from beanie import Document
from tests.support.database import init, server_dsn

pytestmark = pytest.mark.feature


class Event(Document):
    id: UUID = Field(default_factory=uuid4)
    title: str


def dsn_with(option: str) -> str:
    dsn = server_dsn()
    separator = "&" if "?" in dsn else "/?"
    return f"{dsn}{separator}{option}"


@pytest.mark.parametrize(
    "option, representation",
    [
        ("appName=default-client", UuidRepresentation.UNSPECIFIED),
        ("uuidRepresentation=standard", UuidRepresentation.STANDARD),
    ],
    ids=["default-client", "standard-client"],
)
async def test_a_uuid_id_works_on_the_client(
    monkeypatch, option, representation
):
    monkeypatch.setenv("MONGODB_DSN", dsn_with(option))
    async with init(Event) as database:
        codec = database.client.options.codec_options
        assert codec.uuid_representation == representation

        event = await Event(title="x").insert()
        undecoded = Event.get_pymongo_collection().with_options(
            codec_options=CodecOptions(
                uuid_representation=UuidRepresentation.UNSPECIFIED
            )
        )
        raw = await undecoded.find_one({})
        assert raw["_id"] == Binary(event.id.bytes, 4)

        loaded = await Event.get(event.id)
        assert isinstance(loaded.id, UUID)
        assert (await Event.find_one(Event.id == event.id)).title == "x"

        event.title = "y"
        await event.save()
        assert (await Event.get(event.id)).title == "y"

        await event.delete()
        assert await Event.get(event.id) is None
