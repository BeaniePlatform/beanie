"""The report of a real collection matches the declaration: what
`IndexModelField.from_pymongo_index_information` makes of `index_information()`
holds the index Beanie created (docs/odm/indexes.md "Compare with the indexes
in the database")."""

from datetime import datetime

import pytest
from pymongo import IndexModel

from beanie import Document
from beanie.fields import IndexModelField
from tests.support.database import init

pytestmark = pytest.mark.feature


class Booking(Document):
    room: str
    starts_at: datetime

    class Settings:
        indexes = [
            IndexModel(
                [("room", 1), ("starts_at", -1)],
                name="room_starts_at",
                unique=True,
            )
        ]


async def test_the_report_of_a_collection_holds_the_declared_index_and_not_its_variant():
    async with init(Booking):
        info = await Booking.get_pymongo_collection().index_information()

    stored = IndexModelField.from_pymongo_index_information(info)
    declared = IndexModelField(
        IndexModel(
            [("room", 1), ("starts_at", -1)],
            name="room_starts_at",
            unique=True,
        )
    )
    without_unique = IndexModelField(
        IndexModel([("room", 1), ("starts_at", -1)], name="room_starts_at")
    )

    assert [item.name for item in stored] == ["room_starts_at"]
    assert declared in stored
    assert without_unique not in stored
