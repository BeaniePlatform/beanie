"""A `datetime.time` is stored as text in the form pydantic reads and writes;
the text sorts like the time of day for times without a time zone."""

from collections.abc import AsyncIterator
from datetime import UTC, time, timedelta, timezone

import pytest
from pydantic import TypeAdapter

from beanie import Document
from beanie._odm.utils.encoder import Encoder
from tests.support.database import init

pytestmark = pytest.mark.feature

PLUS_TWO = timezone(timedelta(hours=2))

CASES = [
    pytest.param(time(9, 30), "09:30:00", id="whole seconds"),
    pytest.param(time(9, 30, 0, 250000), "09:30:00.250000", id="fraction"),
    pytest.param(time(9, 30, tzinfo=PLUS_TWO), "09:30:00+02:00", id="offset"),
    pytest.param(time(0, 0), "00:00:00", id="midnight"),
    pytest.param(time(23, 59, 59, 999999), "23:59:59.999999", id="last"),
]


class Slot(Document):
    opens_at: time | None = None
    closes_at: time | None = None


@pytest.fixture
async def database() -> AsyncIterator[None]:
    async with init(Slot):
        yield


@pytest.mark.parametrize("value, text", CASES)
def test_the_encoder_gives_the_text(value, text):
    assert Encoder().encode(value) == text


@pytest.mark.parametrize("value, text", CASES)
def test_the_text_is_what_pydantic_writes_and_reads(value, text):
    adapter = TypeAdapter(time)

    assert adapter.dump_json(value) == f'"{text}"'.encode()
    assert adapter.validate_python(text) == value


def test_utc_reads_back_equal_although_pydantic_writes_z():
    value = time(9, 30, tzinfo=UTC)
    adapter = TypeAdapter(time)

    assert adapter.validate_python(Encoder().encode(value)) == value
    assert adapter.validate_python("09:30:00Z") == value


def test_a_time_in_a_dict_and_a_list_is_text():
    assert Encoder().encode({"a": [time(1, 2, 3)]}) == {"a": ["01:02:03"]}


@pytest.mark.parametrize("value, text", CASES)
async def test_a_saved_time_reads_back_equal_and_is_stored_as_text(
    database, value, text
):
    slot = await Slot(opens_at=value, closes_at=value).insert()

    loaded = await Slot.get(slot.id)
    raw = await Slot.beanie_model.pymongo_collection().find_one(
        {"_id": slot.id}
    )

    assert loaded.opens_at == value
    assert loaded.closes_at == value
    assert raw["opens_at"] == text


async def test_a_query_by_equality_finds_the_time(database):
    wanted = await Slot(opens_at=time(9, 30, 0, 250000)).insert()
    await Slot(opens_at=time(9, 30)).insert()

    found = await Slot.find(Slot.opens_at == time(9, 30, 0, 250000)).to_list()

    assert [item.id for item in found] == [wanted.id]


async def test_times_without_a_zone_sort_like_the_time_of_day(database):
    values = [time(17, 45, 30), time(8, 15), time(9, 30), time(9, 30, 0, 5)]
    for value in values:
        await Slot(opens_at=value).insert()

    found = await Slot.find_all().sort("opens_at").to_list()

    assert [item.opens_at for item in found] == sorted(values)
