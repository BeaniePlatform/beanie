"""A key of a dict is stored as text: an Enum member as its value, a number
as its digits. A key reads back as the type of the field."""

import decimal
import enum
import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest

from beanie import Document
from beanie._odm.utils.encoder import Encoder
from beanie.exceptions import ModelError
from tests.support.database import init

pytestmark = pytest.mark.feature


class Shade(enum.Enum):
    RED = "r"
    BLUE = "b"


class Level(enum.IntEnum):
    LOW = 1


class Greenish(enum.StrEnum):
    GREEN = "g"


class Money(enum.Enum):
    AMOUNT = decimal.Decimal("1.50")


class Wrapped(enum.Enum):
    PAIR = (1, 2)
    RAW = b"ab"
    ID = uuid.UUID(int=1)


class Palette(Document):
    counts: dict[Shade, int] = {}
    levels: dict[Level, str] = {}
    greens: dict[Greenish, int] = {}


class Odd:
    def __init__(self, text: str) -> None:
        self.text = text

    def __str__(self) -> str:
        return self.text


@pytest.fixture
async def database() -> AsyncIterator[Any]:
    async with init(Palette) as database:
        yield database


@pytest.mark.parametrize(
    "key, text",
    [
        pytest.param(1, "1", id="int"),
        pytest.param(Shade.RED, "r", id="enum"),
        pytest.param(Level.LOW, "1", id="int-enum"),
        pytest.param(Greenish.GREEN, "g", id="str-enum"),
        pytest.param((1, 2), "(1, 2)", id="tuple"),
        pytest.param(None, "None", id="none"),
        pytest.param(True, "True", id="bool"),
        pytest.param(1.5, "1.5", id="float"),
        pytest.param(b"a", "b'a'", id="bytes"),
        pytest.param(
            uuid.UUID(int=1), "00000000-0000-0000-0000-000000000001", id="uuid"
        ),
    ],
)
def test_a_key_becomes_text(key, text):
    result = Encoder().encode({key: 1})
    assert list(result) == [text]
    assert type(next(iter(result))) is str


@pytest.mark.parametrize("member", list(Wrapped), ids=lambda m: m.name)
def test_an_enum_as_a_key_is_the_text_of_its_value_and_not_encoded(member):
    assert Encoder().encode({member: 1}) == {str(member.value): 1}


def test_a_decimal_enum_key_is_its_text_and_not_decimal128():
    assert Encoder().encode({Money.AMOUNT: 1}) == {"1.50": 1}


def test_enum_keys_become_their_values():
    encoder = Encoder()
    assert encoder.encode({Shade.RED: 1, Shade.BLUE: 2}) == {"r": 1, "b": 2}
    assert encoder.encode({Level.LOW: "x"}) == {"1": "x"}
    assert encoder.encode({Greenish.GREEN: 1}) == {"g": 1}


def test_a_key_with_a_dollar_or_a_dot_is_encoded():
    value = {"$set": 1, "a.b": {"$in": [1], "c.d": 2}}
    assert Encoder().encode(value) == value


def test_two_keys_with_a_text_that_is_not_valid_utf8_collide_by_their_bytes():
    with pytest.raises(ModelError):
        Encoder().encode({Odd("\ud800"): 1, Odd("\ud800"): 2})
    assert list(Encoder().encode({Odd("\ud800"): 1, Odd("\ud801"): 2})) == [
        "\ud800",
        "\ud801",
    ]


async def test_a_dict_with_enum_keys_round_trips(database):
    palette = await Palette(
        counts={Shade.RED: 3},
        levels={Level.LOW: "l"},
        greens={Greenish.GREEN: 1},
    ).insert()
    stored = await Palette.get(palette.id)
    assert stored.counts == {Shade.RED: 3}
    assert stored.levels == {Level.LOW: "l"}
    assert stored.greens == {Greenish.GREEN: 1}
    raw = await Palette.beanie_model.pymongo_collection().find_one({})
    assert raw["counts"] == {"r": 3}
