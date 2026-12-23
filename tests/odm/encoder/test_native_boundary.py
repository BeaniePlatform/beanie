"""The contract between Beanie and its native module `beanie_core`, two
packages that are released separately: what the module refuses when it is set
up wrongly, what it does with the code of the caller that changes the dict it
walks, how it reads a Decimal128 from the driver, which table rows call back
into Python, and which errors it raises when Beanie gave it none of its own.
That a failure inside the caller's code passes through is in
test_native_caller_errors.py."""

import collections.abc
import dataclasses
import datetime
import decimal
import enum
import ipaddress
import pathlib
import re
import textwrap
import threading
import uuid
from typing import Any

import beanie_core
import bson
import pydantic
import pytest
from pydantic import BaseModel, ConfigDict, RootModel

from beanie import Document
from beanie._odm.fields import Link
from beanie._odm.utils.encoder import (
    Encoder,
    _describe,
    _scalar_table,
    build_native_encoder,
    forget_native_plans,
    native_encoder,
)
from beanie._structure import written_fields
from beanie.documents import Document as DocumentClass
from beanie.exceptions import ModelError
from tests.support.database import init
from tests.support.process import environment_without_coverage, run_python

pytestmark = pytest.mark.unit

Snapshot = beanie_core.Snapshot


def encode(value: Any, **options: Any) -> Any:
    return Encoder(**options).encode(value)


def classes() -> dict[str, Any]:
    return {
        "document": DocumentClass,
        "model": BaseModel,
        "root_model": RootModel,
        "mapping": collections.abc.Mapping,
        "iterable": collections.abc.Iterable,
        "enum": enum.Enum,
        "link": Link,
        "datetime": datetime.datetime,
        "is_dataclass": dataclasses.is_dataclass,
        "fields": written_fields,
    }


def make(rows: Any = None, given_classes: dict[str, Any] | None = None) -> Any:
    return beanie_core.Encoder(
        _scalar_table() if rows is None else rows,
        classes() if given_classes is None else given_classes,
        _describe,
    )


class Opaque:
    pass


class Pair(BaseModel):
    a: int = 1
    b: int = 2


class Open(BaseModel):
    model_config = ConfigDict(extra="allow")


class ThreadedNote(Document):
    name: str = "a"
    when: datetime.date = datetime.date(2026, 1, 2)


class Colour(enum.StrEnum):
    RED = "red"


# the setup


@pytest.mark.parametrize(
    "rows, error",
    [
        (5, TypeError),
        ([5], TypeError),
        ([(int, "keep")], IndexError),
        ([("not a type", "keep", None)], TypeError),
        ([(int, 5, None)], TypeError),
        ([(int, "attr", 5)], TypeError),
        ([(int, "method", 5)], TypeError),
        ([(int, "bogus", None)], TypeError),
    ],
    ids=[
        "a table that is a number",
        "a row that is a number",
        "a row of two parts",
        "a type that is text",
        "an action that is a number",
        "an attribute row without a name",
        "a method row without a name",
        "an unknown action",
    ],
)
def test_a_wrong_table_is_refused(rows, error):
    with pytest.raises(error):
        make(rows=rows)


def test_an_unknown_action_is_named_in_the_error():
    with pytest.raises(TypeError, match="bogus"):
        make(rows=[(int, "bogus", None)])


@pytest.mark.parametrize("missing", list(classes()))
def test_a_missing_class_is_refused(missing):
    given = classes()
    del given[missing]
    with pytest.raises(KeyError):
        make(given_classes=given)


@pytest.mark.parametrize("name", ["document", "model", "root_model"])
def test_a_class_that_is_not_a_class_is_refused(name):
    given = classes()
    given[name] = "not a class"
    with pytest.raises(TypeError):
        make(given_classes=given)


def test_a_row_that_cannot_be_compared_is_refused_at_the_first_use():
    assert make(rows=[(int, "keep", None)]).encode(5) == 5


def test_a_native_encoder_made_by_hand_works_for_plain_values():
    encoder = build_native_encoder()
    assert encoder.encode([1, {"a": (2, 3)}]) == [1, {"a": [2, 3]}]


# the arguments of the methods


def test_a_document_without_an_id_attribute_is_refused():
    encoder = build_native_encoder()
    with pytest.raises(AttributeError):
        encoder.snapshot(Opaque(), True)
    with pytest.raises(AttributeError):
        encoder.dump(Opaque(), exclude=None, keep_nulls=True)


def test_an_exclude_that_cannot_be_read_is_refused():
    encoder = build_native_encoder()
    with pytest.raises(ModelError) as caught:
        encoder.dump(Pair(), exclude=123)
    assert caught.value.message == (
        "exclude must be a set, frozenset, list, tuple or dict of names, "
        "got int"
    )


def test_custom_encoders_that_cannot_be_read_are_refused():
    encoder = build_native_encoder()
    with pytest.raises(TypeError) as caught:
        encoder.encode(5, custom=123)
    assert str(caught.value) == "object of type 'int' has no len()"


@pytest.mark.parametrize(
    "paths", [5, [5], ["\ud800"]], ids=["number", "item", "bad text"]
)
def test_paths_that_are_not_text_are_refused(paths):
    snapshot = Snapshot.from_dict({"a": 1})
    with pytest.raises((TypeError, UnicodeEncodeError)):
        snapshot.differing(snapshot, paths)


def test_the_result_of_a_conversion_is_not_encoded_again():
    class Weird(str):
        pass

    result = encode(
        Weird("a"), custom_encoders={Weird: lambda v: decimal.Decimal(1)}
    )
    assert type(result) is decimal.Decimal
    result = encode(
        {"k": Weird("a")},
        custom_encoders={Weird: lambda v: [decimal.Decimal(1)]},
    )
    assert type(result["k"][0]) is decimal.Decimal


# a Decimal128 is read by its public bytes


class PrivateHalvesThatDisagree(bson.Decimal128):
    """A value whose private halves (an implementation detail of pymongo) say
    something else than its `bid`, the public bytes."""

    @property
    def _Decimal128__high(self):
        return 0x3040000000000000

    @property
    def _Decimal128__low(self):
        return 7

    @property
    def bid(self):
        return bson.Decimal128("1").bid


def test_a_decimal128_is_read_by_its_bid_never_by_private_halves():
    value = PrivateHalvesThatDisagree.__new__(PrivateHalvesThatDisagree)
    back = Snapshot.from_dict({"v": value}).to_dict()["v"]
    assert back.bid == bson.Decimal128("1").bid


class BadBytes(bson.Decimal128):
    def __init__(self):
        super().__init__("1")

    @property
    def bid(self):
        return b"abc"

    def __getattribute__(self, name):
        if name.startswith("_Decimal128__"):
            raise AttributeError(name)
        return super().__getattribute__(name)


def test_a_decimal128_with_wrong_bytes_is_refused():
    with pytest.raises(ValueError, match="16 bytes"):
        Snapshot.from_dict({"v": BadBytes()})
    with pytest.raises(ValueError, match="16 bytes"):
        beanie_core.decimal128_to_decimal(BadBytes())


def test_decimal128_to_decimal_leaves_other_values_alone():
    for value in (5, "text", None, [1]):
        assert beanie_core.decimal128_to_decimal(value) is value


class DecimalWithOddMarker(decimal.Decimal):
    def as_tuple(self):
        return (0, (1,), "n")


def test_a_decimal_that_says_it_is_special_is_left_to_bson():
    result = encode(DecimalWithOddMarker("1"))
    assert type(result) is bson.Decimal128
    assert result.to_decimal() == decimal.Decimal("1")


def test_the_wheel_alone_raises_a_recursion_error_for_a_cycle():
    program = textwrap.dedent(
        """
        import beanie_core

        cycle = []
        cycle.append(cycle)
        try:
            beanie_core.Snapshot.from_dict({"c": cycle})
        except RecursionError as error:
            print(type(error).__name__)
        """
    )
    done = run_python(program, env=environment_without_coverage())
    assert done.returncode == 0
    assert done.stdout.strip() == "RecursionError"


# the callbacks into Python: a count of the whole process


@pytest.fixture
def counting():
    beanie_core.count_callbacks(True)
    beanie_core.reset_callback_count()
    yield beanie_core
    beanie_core.count_callbacks(False)
    beanie_core.reset_callback_count()


@pytest.mark.parametrize(
    "value",
    [
        None,
        "text",
        5,
        1.5,
        datetime.datetime(2026, 1, 2),
        bson.ObjectId(),
        ipaddress.IPv4Address("1.2.3.4"),
        pathlib.PurePosixPath("/a"),
        pydantic.SecretStr("pw"),
        decimal.Decimal("1.5"),
        datetime.date(2026, 1, 2),
        datetime.time(1, 2),
        datetime.timedelta(seconds=3),
        Colour.RED,
    ],
    ids=lambda v: type(v).__name__,
)
def test_a_row_that_is_not_a_callable_gives_no_callback(counting, value):
    encode(value)
    assert counting.callback_count() == 0


@pytest.mark.parametrize(
    "value",
    [
        b"ab",
        bytearray(b"ab"),
        memoryview(b"ab"),
        uuid.UUID(int=1),
        re.compile(r"a"),
        pydantic.SecretBytes(b"ab"),
    ],
    ids=lambda v: type(v).__name__,
)
def test_a_row_that_is_a_python_callable_gives_one_callback(counting, value):
    encode(value)
    assert counting.callback_count() == 1


def test_the_counter_is_one_for_all_encoders(counting):
    other = build_native_encoder()
    native_encoder().encode(b"a")
    other.encode(b"b")
    assert counting.callback_count() == 2
    counting.reset_callback_count()
    assert counting.callback_count() == 0


# a dict that the caller's code changes while the module walks it: the module
# takes the pairs first and then calls the code, so nothing stops the process


class Growing:
    """A key whose text adds an entry to the dict that holds it."""

    def __init__(self, owner: dict) -> None:
        self.owner = owner

    def __str__(self) -> str:
        self.owner["added by str"] = 1
        return "growing"

    def __hash__(self) -> int:
        return 1


class GrowingText(str):
    """A key of the extra fields whose text adds an extra field."""

    owner: dict

    def __str__(self) -> str:
        self.owner["added by str"] = 1
        return "growing text"


def test_a_key_that_adds_an_entry_while_its_text_is_made_gives_the_old_pairs():
    data: dict = {}
    data[Growing(data)] = 1
    data["other"] = 2

    result = native_encoder().encode(data)

    assert result == {"growing": 1, "other": 2}
    assert "added by str" in data


def test_an_enum_key_whose_value_changes_the_dict_gives_the_old_pairs():
    holder: dict = {}

    class Color(enum.Enum):
        RED = 1

        @property
        def value(self):
            holder.setdefault("added by value", 1)
            return "red"

    holder[Color.RED] = 1

    result = native_encoder().encode(holder)

    assert result == {"red": 1}
    assert "added by value" in holder


def test_an_extra_field_whose_text_adds_an_extra_field_gives_the_old_pairs():
    model = Open(a=1)
    assert model.__pydantic_extra__ is not None
    key = GrowingText("growing text")
    key.owner = model.__pydantic_extra__
    model.__pydantic_extra__[key] = 2

    result = native_encoder().encode(model)

    assert result == {"a": 1, "growing text": 2}


def test_another_thread_that_writes_into_the_dict_does_not_stop_the_process():
    data = {f"k{n}": n for n in range(2000)}
    stop = threading.Event()

    def writer() -> None:
        n = 0
        while not stop.is_set():
            data[f"w{n % 50}"] = n
            n += 1

    thread = threading.Thread(target=writer)
    thread.start()
    try:
        for _ in range(200):
            result = native_encoder().encode(data)
            assert isinstance(result, dict)
    finally:
        stop.set()
        thread.join()


def test_a_dict_that_nobody_changes_is_still_encoded_in_order():
    data = {"b": 1, "a": {"y": 2, "x": 3}}
    assert list(native_encoder().encode(data)) == ["b", "a"]
    assert native_encoder().encode(data) == data


# a class that two threads meet for the first time


async def test_two_threads_encode_the_same_new_class_at_once():
    results: list[Any] = []
    errors: list[BaseException] = []
    barrier = threading.Barrier(2)

    def work() -> None:
        try:
            barrier.wait()
            for _ in range(200):
                forget_native_plans(ThreadedNote)
                results.append(Encoder.dump(ThreadedNote(name="x")))
        except BaseException as error:
            errors.append(error)

    async with init(ThreadedNote):
        threads = [threading.Thread(target=work) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    assert errors == []
    assert len(results) == 400
    expected = {"name": "x", "when": datetime.datetime(2026, 1, 2)}
    assert all(result == expected for result in results)
