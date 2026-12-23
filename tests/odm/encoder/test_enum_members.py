"""An Enum member is written as its value, whatever kind of Enum it is; the
value is encoded again by the table; an Enum that also is a text, a path or
an address takes the row for that value."""

import datetime
import decimal
import enum
import ipaddress
import pathlib
import uuid
from typing import Any

import bson
import pydantic_core
import pytest

from beanie._odm.utils.encoder import Encoder
from beanie.exceptions import NestingTooDeepError
from tests.support.encoded import assert_encodes_to, same

pytestmark = pytest.mark.unit


class Colour(enum.StrEnum):
    RED = "red"


class Level(enum.IntEnum):
    LOW = 1


class Ratio(float, enum.Enum):
    HALF = 0.5


class RawBytes(bytes, enum.Enum):
    A = b"ab"


class WithDecimal(decimal.Decimal, enum.Enum):
    ONE = "1.5"


class WithDate(datetime.date, enum.Enum):
    DAY = (2026, 1, 2)


class Shade(enum.Enum):
    RED = "red"
    BLUE = "blue"


class Pair(enum.Enum):
    BOTH = (1, 2)


class Inner(enum.Enum):
    X = 1


class Wrapped(enum.Enum):
    DEC = decimal.Decimal("1.5")
    DAY = datetime.date(2026, 1, 2)
    ID = uuid.UUID(int=1)
    PATH = pathlib.PurePosixPath("/a")
    PAIR = (1, 2)
    RAW = b"ab"
    CLOCK = datetime.time(1, 2, 3)
    NESTED = Inner.X
    LST = (3, (4, 5))


class PathEnum(pathlib.PurePosixPath, enum.Enum):
    A = "/a/b"


class AddressEnum(ipaddress.IPv4Address, enum.Enum):
    A = "1.2.3.4"


class PathValue(enum.Enum):
    A = pathlib.PurePosixPath("/a/b")


class AddressValue(enum.Enum):
    A = ipaddress.IPv4Address("1.2.3.4")


class UrlValue(enum.Enum):
    A = pydantic_core.Url("https://example.com/x")


class SelfValued(enum.Enum):
    A = 1

    @property
    def value(self) -> Any:
        return self


# class E(str, Enum), made with the functional API
Mixed = enum.Enum("Mixed", {"M": "m"}, type=str)


class Plain(enum.Enum):
    P = "p"


WRAPPED_VALUES: dict[Wrapped, Any] = {
    Wrapped.DEC: bson.Decimal128("1.5"),
    Wrapped.DAY: datetime.datetime(2026, 1, 2),
    Wrapped.ID: bson.Binary.from_uuid(uuid.UUID(int=1)),
    Wrapped.PATH: "/a",
    Wrapped.PAIR: [1, 2],
    Wrapped.RAW: bson.Binary(b"ab", 0),
    Wrapped.CLOCK: "01:02:03",
    Wrapped.NESTED: 1,
    Wrapped.LST: [3, [4, 5]],
}


@pytest.mark.parametrize(
    "member, expected",
    [
        pytest.param(Colour.RED, "red", id="str-enum"),
        pytest.param(Level.LOW, 1, id="int-enum"),
        pytest.param(Ratio.HALF, 0.5, id="float-enum"),
        pytest.param(RawBytes.A, bson.Binary(b"ab", 0), id="bytes-enum"),
        pytest.param(
            WithDecimal.ONE, bson.Decimal128("1.5"), id="decimal-enum"
        ),
        pytest.param(
            WithDate.DAY, datetime.datetime(2026, 1, 2), id="date-enum"
        ),
        pytest.param(Shade.RED, "red", id="plain-enum"),
        pytest.param(Pair.BOTH, [1, 2], id="tuple-value"),
    ],
)
def test_an_enum_takes_the_first_row_that_it_fits(member, expected):
    assert_encodes_to(member, expected)


@pytest.mark.parametrize("member", list(Wrapped), ids=lambda m: m.name)
def test_the_value_of_an_enum_member_is_encoded_again(member):
    assert_encodes_to(member, WRAPPED_VALUES[member])
    assert_encodes_to([member], [WRAPPED_VALUES[member]])


@pytest.mark.parametrize(
    "member, expected",
    [
        pytest.param(PathEnum.A, "/a/b", id="path-enum"),
        pytest.param(AddressEnum.A, "1.2.3.4", id="address-enum"),
        pytest.param(PathValue.A, "/a/b", id="path-value"),
        pytest.param(AddressValue.A, "1.2.3.4", id="address-value"),
        pytest.param(UrlValue.A, "https://example.com/x", id="url-value"),
    ],
)
def test_an_enum_with_a_text_row_is_the_text_of_its_value(member, expected):
    assert_encodes_to(member, expected)
    assert_encodes_to([member], [expected])


@pytest.mark.parametrize(
    "member, value",
    [
        pytest.param(Colour.RED, "red", id="StrEnum"),
        pytest.param(Level.LOW, 1, id="IntEnum"),
        pytest.param(Mixed("m"), "m", id="str-and-Enum"),
        pytest.param(Plain.P, "p", id="Enum"),
    ],
)
def test_every_kind_of_enum_member_is_its_value_alone_and_inside_a_container(
    member, value
):
    """The result does not depend on the kind of the enum. `type(x) is
    type(value)` rejects the member, which is also a str."""
    encoder = Encoder()
    for encoded, expected in (
        (encoder.encode(member), value),
        (encoder.encode({"k": member}), {"k": value}),
        (encoder.encode([member]), [value]),
    ):
        assert same(encoded, expected), f"{encoded!r} != {expected!r}"
    assert type(encoder.encode(member)) is type(value)


def test_an_enum_whose_value_is_itself_is_nested_too_deep():
    with pytest.raises(NestingTooDeepError):
        Encoder().encode(SelfValued.A)
