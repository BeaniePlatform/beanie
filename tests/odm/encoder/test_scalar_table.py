"""The table of scalar types: what each Python type becomes when it is
written, and the Python type of the result. Expected values come from the
`bson` documentation, never from the code under test."""

import datetime
import decimal
import ipaddress
import pathlib
import re
import uuid
from collections import OrderedDict
from collections.abc import Iterator, Mapping
from types import MappingProxyType
from typing import Any

import bson
import pydantic
import pydantic_core
import pytest
from pydantic import AnyUrl, SecretBytes, SecretStr

from beanie import Document
from beanie._odm.fields import Link, raw_ref
from beanie._odm.utils.encoder import Encoder, _scalar_table
from beanie.fields import PydanticObjectId
from tests.support.encoded import assert_encodes_to, d128

pytestmark = pytest.mark.unit


class Target(Document):
    title: str = ""


class StampedDatetime(datetime.datetime):
    pass


class LabelledBinary(bson.Binary):
    pass


class PreciseDecimal(decimal.Decimal):
    pass


class LabelledText(str):
    pass


class LabelledNumber(int):
    pass


class WindowsPath(pathlib.PureWindowsPath):
    pass


class BytesWithIteration(bytes):
    def __iter__(self) -> Iterator[int]:
        return iter([1, 2, 3])


class TextWithIteration(str):
    def __iter__(self) -> Iterator[str]:
        return iter(["x"])


class MappingThatIterates(Mapping):
    def __init__(self, data: dict[str, Any]) -> None:
        self._data = data

    def __getitem__(self, key: Any) -> Any:
        return self._data[key]

    def __iter__(self) -> Iterator[Any]:
        return iter(self._data)

    def __len__(self) -> int:
        return len(self._data)


class MappingOfOne(Mapping):
    def __getitem__(self, key: str) -> Any:
        return {"price": decimal.Decimal(1)}[key]

    def __iter__(self) -> Iterator[str]:
        return iter(["price"])

    def __len__(self) -> int:
        return 1


class OperatorObject(Mapping):
    def __init__(self, **items: Any) -> None:
        self._items = items

    def __getitem__(self, key: str) -> Any:
        return self._items[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self._items)

    def __len__(self) -> int:
        return len(self._items)


OBJECT_ID = bson.ObjectId("5eb7cf5a86d9755df3a6c593")
DAY = datetime.datetime(2026, 1, 2, 3, 4, 5)
NO_ZONE = datetime.timezone(datetime.timedelta(hours=-5))
A_UUID = uuid.UUID(int=1)

SCALAR_ROWS: list[Any] = [
    pytest.param(None, None, id="none"),
    pytest.param("s", "s", id="str"),
    pytest.param("", "", id="empty-str"),
    pytest.param(5, 5, id="int"),
    pytest.param(True, True, id="bool"),
    pytest.param(2**70, 2**70, id="int-beyond-64-bits"),
    pytest.param(1.5, 1.5, id="float"),
    pytest.param(LabelledText("a"), LabelledText("a"), id="str-subclass"),
    pytest.param(LabelledNumber(1), LabelledNumber(1), id="int-subclass"),
    pytest.param(DAY, DAY, id="naive-datetime"),
    pytest.param(
        DAY.replace(tzinfo=datetime.UTC),
        DAY.replace(tzinfo=datetime.UTC),
        id="aware-datetime",
    ),
    pytest.param(
        StampedDatetime(2026, 1, 2),
        StampedDatetime(2026, 1, 2),
        id="datetime-subclass",
    ),
    pytest.param(
        datetime.date(2026, 1, 2), datetime.datetime(2026, 1, 2), id="date"
    ),
    pytest.param(datetime.time(21, 5, 7), "21:05:07", id="time"),
    pytest.param(
        datetime.time(21, 5, 7, 125000), "21:05:07.125000", id="time-micro"
    ),
    pytest.param(
        datetime.time(21, 5, 7, tzinfo=NO_ZONE),
        "21:05:07-05:00",
        id="time-offset",
    ),
    pytest.param(datetime.timedelta(seconds=90), 90.0, id="timedelta"),
    pytest.param(
        datetime.timedelta(days=1, seconds=2, microseconds=500000),
        86402.5,
        id="timedelta-fraction",
    ),
    pytest.param(
        datetime.timedelta(days=1, hours=2, seconds=30),
        float(datetime.timedelta(days=1, hours=2, seconds=30).total_seconds()),
        id="timedelta-total-seconds",
    ),
    pytest.param(bson.Binary(b"xy"), bson.Binary(b"xy"), id="binary"),
    pytest.param(
        bson.Binary(b"x", 5), bson.Binary(b"x", 5), id="binary-subtype"
    ),
    pytest.param(
        LabelledBinary(b"x", 5),
        LabelledBinary(b"x", 5),
        id="binary-subclass",
    ),
    pytest.param(bson.DBRef("c", 1), bson.DBRef("c", 1), id="dbref"),
    pytest.param(
        bson.DBRef("c", A_UUID),
        bson.DBRef("c", bson.Binary.from_uuid(A_UUID)),
        id="dbref-uuid",
    ),
    pytest.param(
        bson.DBRef("c", A_UUID, database="other", note="k"),
        bson.DBRef(
            "c", bson.Binary.from_uuid(A_UUID), database="other", note="k"
        ),
        id="dbref-uuid-with-database-and-extra",
    ),
    pytest.param(
        bson.DBRef("c", decimal.Decimal("1.50")),
        bson.DBRef("c", d128("1.50")),
        id="dbref-decimal",
    ),
    pytest.param(d128("1.5"), d128("1.5"), id="decimal128"),
    pytest.param(bson.MaxKey(), bson.MaxKey(), id="max-key"),
    pytest.param(bson.MinKey(), bson.MinKey(), id="min-key"),
    pytest.param(OBJECT_ID, OBJECT_ID, id="object-id"),
    pytest.param(
        PydanticObjectId(OBJECT_ID),
        PydanticObjectId(OBJECT_ID),
        id="pydantic-object-id",
    ),
    pytest.param(bson.Regex("a", "i"), bson.Regex("a", "i"), id="regex"),
    pytest.param(bson.Regex("a", 0), bson.Regex("a", 0), id="regex-no-flags"),
    pytest.param(bson.Timestamp(1, 2), bson.Timestamp(1, 2), id="timestamp"),
    pytest.param(bson.DatetimeMS(5), bson.DatetimeMS(5), id="datetime-ms"),
    pytest.param(bson.Int64(5), bson.Int64(5), id="int64"),
    pytest.param(
        ipaddress.IPv4Address("192.168.1.1"), "192.168.1.1", id="ipv4-address"
    ),
    pytest.param(
        ipaddress.IPv4Interface("192.168.1.1/24"),
        "192.168.1.1/24",
        id="ipv4-interface",
    ),
    pytest.param(
        ipaddress.IPv4Network("192.168.1.0/24"),
        "192.168.1.0/24",
        id="ipv4-network",
    ),
    pytest.param(ipaddress.IPv6Address("::1"), "::1", id="ipv6-address"),
    pytest.param(
        ipaddress.IPv6Interface("::1/128"), "::1/128", id="ipv6-interface"
    ),
    pytest.param(ipaddress.IPv6Network("::/64"), "::/64", id="ipv6-network"),
    pytest.param(pathlib.PurePosixPath("/a/b"), "/a/b", id="posix-path"),
    pytest.param(pathlib.PureWindowsPath("a/b"), "a\\b", id="windows-path"),
    pytest.param(WindowsPath("c:/x"), "c:\\x", id="windows-path-subclass"),
    pytest.param(
        pathlib.PurePath("etc") / "hosts",
        str(pathlib.PurePath("etc") / "hosts"),
        id="pure-path",
    ),
    pytest.param(
        pathlib.Path("/a/b"), str(pathlib.Path("/a/b")), id="concrete-path"
    ),
    pytest.param(
        AnyUrl("https://example.org"),
        "https://example.org/",
        id="url-gets-a-slash",
    ),
    pytest.param(
        AnyUrl("https://example.com/x"), "https://example.com/x", id="url"
    ),
    pytest.param(
        pydantic_core.Url("https://example.com/a"),
        "https://example.com/a",
        id="core-url",
    ),
    pytest.param(SecretStr("hunter2"), "hunter2", id="secret-str"),
    pytest.param(
        SecretBytes(b"hunter2"), bson.Binary(b"hunter2", 0), id="secret-bytes"
    ),
    pytest.param(b"ab", bson.Binary(b"ab", 0), id="bytes"),
    pytest.param(bytearray(b"ab"), bson.Binary(b"ab", 0), id="bytearray"),
    pytest.param(memoryview(b"ab"), bson.Binary(b"ab", 0), id="memoryview"),
    pytest.param(decimal.Decimal("1.50"), d128("1.50"), id="decimal"),
    pytest.param(decimal.Decimal("1.25"), d128("1.25"), id="decimal-quarter"),
    pytest.param(PreciseDecimal("1.50"), d128("1.50"), id="decimal-subclass"),
    pytest.param(A_UUID, bson.Binary.from_uuid(A_UUID), id="uuid"),
    pytest.param(
        re.compile(r"a.b", re.I),
        bson.Regex.from_native(re.compile(r"a.b", re.I)),
        id="compiled-pattern-ignore-case",
    ),
    pytest.param(
        re.compile(r"^AA.*CC$"),
        bson.Regex.from_native(re.compile(r"^AA.*CC$")),
        id="compiled-pattern",
    ),
]


def test_a_compiled_pattern_keeps_its_flags():
    encoded = Encoder().encode(re.compile(r"^AA.*CC$", re.I))
    assert isinstance(encoded, bson.Regex)
    assert encoded.pattern == r"^AA.*CC$"
    assert encoded.flags & re.I


def test_a_url_in_a_model_becomes_its_text():
    class Holder(pydantic.BaseModel):
        url: AnyUrl

    holder = Holder(url=AnyUrl("https://example.com/x"))
    assert_encodes_to(holder.url, "https://example.com/x")
    assert_encodes_to(holder, {"url": "https://example.com/x"})


def test_a_string_is_never_split_into_characters():
    assert_encodes_to("abc", "abc")


def test_a_scalar_row_wins_over_the_iterable_rule():
    assert_encodes_to(BytesWithIteration(b"ab"), bson.Binary(b"ab", 0))
    assert_encodes_to(TextWithIteration("abc"), TextWithIteration("abc"))


def test_a_bytes_row_is_a_copy_with_subtype_zero():
    source = bytearray(b"ab")
    result = Encoder().encode(source)
    source[0] = 0
    assert result == bson.Binary(b"ab", 0)
    assert result.subtype == 0


def test_a_link_gives_its_ref_never_the_wrapper():
    ref = bson.DBRef("things", OBJECT_ID)
    link = Link(ref, Target)
    assert Encoder().encode(link) is ref
    assert_encodes_to(link, ref)
    assert_encodes_to([link, {"x": link}], [ref, {"x": ref}])


def test_a_link_with_uuid_or_decimal_id_encodes_dbref_id():
    uuid_link = Link(bson.DBRef("things", A_UUID), Target)
    assert_encodes_to(
        uuid_link,
        bson.DBRef("things", bson.Binary.from_uuid(A_UUID)),
    )
    decimal_link = Link(bson.DBRef("things", decimal.Decimal("2.50")), Target)
    assert_encodes_to(
        decimal_link,
        bson.DBRef("things", d128("2.50")),
    )


CONTAINER_ROWS: list[Any] = [
    pytest.param([], [], id="empty-list"),
    pytest.param(
        [1, [2, (3, 4)], {"a": {5}}],
        [1, [2, [3, 4]], {"a": [5]}],
        id="nested-containers",
    ),
    pytest.param((1, "a"), [1, "a"], id="tuple"),
    pytest.param({7}, [7], id="set"),
    pytest.param(frozenset({"a"}), ["a"], id="frozenset"),
    pytest.param(range(3), [0, 1, 2], id="range"),
    pytest.param((n for n in range(3)), [0, 1, 2], id="generator"),
    pytest.param(
        [[decimal.Decimal("1")], {"a": (1,)}],
        [[d128("1")], {"a": [1]}],
        id="decimal-in-containers",
    ),
    pytest.param({"b": 1, "a": 2}, {"b": 1, "a": 2}, id="dict-order"),
    pytest.param(
        {"nested": {"d": decimal.Decimal("1")}, "u": A_UUID},
        {"nested": {"d": d128("1")}, "u": bson.Binary.from_uuid(A_UUID)},
        id="nested-dict",
    ),
    pytest.param(MappingProxyType({"a": 1}), {"a": 1}, id="mapping-proxy"),
    pytest.param(
        OrderedDict([("z", 1), ("a", 2)]),
        {"z": 1, "a": 2},
        id="ordered-dict",
    ),
    pytest.param(
        MappingOfOne(), {"price": d128("1")}, id="mapping-that-is-no-dict"
    ),
]


@pytest.mark.parametrize("value, expected", SCALAR_ROWS + CONTAINER_ROWS)
def test_every_row_of_the_table_gives_its_type_and_value(value, expected):
    assert_encodes_to(value, expected)


def test_a_mapping_that_is_also_iterable_is_a_dict():
    assert_encodes_to(
        MappingThatIterates({"a": 1, "b": [2]}), {"a": 1, "b": [2]}
    )


def test_a_query_with_an_operator_object_and_expression_fields_is_a_plain_dict():
    query = {
        raw_ref("a.b"): OperatorObject(**{"$gt": 1, "$in": [1, 2]}),
        "c": raw_ref("d"),
    }
    result = Encoder().encode(query)
    assert result == {"a.b": {"$gt": 1, "$in": [1, 2]}, "c": "d"}
    assert type(result) is dict
    assert type(result["a.b"]) is dict
    assert all(type(key) is str for key in result)


def _classes_of_the_codec_table() -> list[type]:
    from beanie._codec.types import TABLE

    return sorted(
        {
            cls
            for row in TABLE
            for cls in (*row.type_classes, *row.value_classes)
        },
        key=lambda cls: cls.__qualname__,
    )


@pytest.mark.parametrize(
    "cls", _classes_of_the_codec_table(), ids=lambda cls: cls.__qualname__
)
def test_the_encoder_knows_every_class_of_the_codec_table(cls):
    """A class that the codec table names is a class the native encoder has
    a row for (the row of a base class counts: Int64 is an int, Code is a
    str)."""
    assert any(issubclass(cls, row[0]) for row in _scalar_table())
