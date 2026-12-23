"""One rule at every place where the native encoder calls into Python: the code
of the caller (a property, a `__str__`, an `__iter__`, a class check, a
description of a class, a custom encoder) raises, and the error comes out of
the module as it is, with the caller's own type and text. A wrong argument or
a wrong description of a class is refused with the builtin error of Python,
never with a crash. Every call site of the module is one case of one test."""

import abc
import collections.abc
import dataclasses
import datetime
import decimal
import enum
import ipaddress
import pathlib
from collections.abc import Callable, Iterator, Mapping
from typing import Any

import beanie_core
import bson
import pydantic
import pytest
from pydantic import BaseModel, ConfigDict, RootModel

from beanie import Document
from beanie._odm.fields import Link
from beanie._odm.state import encode_tree
from beanie._odm.utils.encoder import (
    Encoder,
    _describe,
    _scalar_table,
)
from beanie._structure import written_fields
from beanie.documents import Document as DocumentClass
from beanie.exceptions import ModelError
from tests.support.database import init

pytestmark = pytest.mark.contract

Snapshot = beanie_core.Snapshot


class Boom(Exception):
    pass


class Described(Document):
    n: int = 1


class Target(Document):
    s: str = "t"


class Linker(Document):
    link: Link[Target]
    many: list[Link[Target]] = []


class Tag:
    pass


class Wild:
    """An object whose class cannot be asked for (isinstance fails)."""

    @property
    def __class__(self):
        raise Boom("class")


class Holder(Document):
    value: Any = None

    model_config = ConfigDict(arbitrary_types_allowed=True)

    class Settings:
        bson_encoders = {Tag: lambda value: Wild()}


ARMED: set[int] = set()


class IdFails(Document):
    n: int = 1

    def __getattribute__(self, name):
        if name == "id" and id(self) in ARMED:
            raise Boom("id")
        return super().__getattribute__(name)


@pytest.fixture
async def database():
    async with init(Described, Target, Linker, Holder, IdFails) as database:
        yield database


def encode(value: Any, **options: Any) -> Any:
    return Encoder(**options).encode(value)


def native_classes() -> dict[str, Any]:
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


def encoder_with(describe: Callable[[Any], Any]) -> Any:
    return beanie_core.Encoder(_scalar_table(), native_classes(), describe)


class HostileCheck(abc.ABC):
    """A class whose subclass check raises (the hook of an abstract base
    class: no metaclass of our own)."""

    @classmethod
    def __subclasshook__(cls, subclass):
        raise Boom("check")

    @abc.abstractmethod
    def never_called(self) -> None: ...


class BadKey:
    def __str__(self):
        raise Boom("key")


class BadEnum(enum.Enum):
    A = 1

    @property
    def value(self):
        raise Boom("value")


class Names(list):
    def __iter__(self):
        yield "a"
        raise Boom("names")


class NamesAtOnce(list):
    def __iter__(self):
        raise Boom("names")


class OnlyExtras(BaseModel):
    model_config = ConfigDict(extra="allow")


class ItemsMapping(collections.abc.Mapping):
    """A mapping whose `items()` answers what the case says."""

    def __init__(self, answer: Callable[[], Any]) -> None:
        self.answer = answer

    def __getitem__(self, key):
        raise KeyError(key)

    def __iter__(self):
        return iter(())

    def __len__(self):
        return 0

    def items(self):
        return self.answer()


class ItemsDict(dict):
    """Custom encoders whose `items()` answers what the case says."""

    def __init__(self, answer: Callable[[], Any]) -> None:
        super().__init__({int: lambda value: value})
        self.answer = answer

    def items(self):
        return self.answer()


class FakeTuple(decimal.Decimal):
    """A Decimal whose parts come from the case."""

    def __new__(cls, given: Any) -> "FakeTuple":
        value = super().__new__(cls, "1")
        value.given = given
        return value

    def as_tuple(self):
        if isinstance(self.given, Exception):
            raise self.given
        return self.given


class BrokenBid(bson.Decimal128):
    """A Decimal128 that tells its bytes only through `bid`."""

    def __init__(self, answer: Any) -> None:
        super().__init__("1")
        self.__dict__["answer"] = answer

    @property
    def bid(self):
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer

    def __getattribute__(self, name):
        if name.startswith("_Decimal128__"):
            raise AttributeError(name)
        return super().__getattribute__(name)


def broken_object_id(answer: Any) -> bson.ObjectId:
    class BrokenId(bson.ObjectId):
        @property
        def binary(self):
            if isinstance(answer, Exception):
                raise answer
            return answer

    return BrokenId()


def fails_on_the_second() -> Iterator[int]:
    yield 1
    raise Boom("second")


def pairs_that_fail() -> Iterator[tuple[str, int]]:
    yield ("a", 1)
    raise Boom("items")


class BigAbs(int):
    def __abs__(self):
        raise Boom("abs")


class BigBitLength(int):
    def bit_length(self):
        raise Boom("bit_length")


class BigBitLengthText(int):
    def bit_length(self):
        return "not a number"


class BigLess(int):
    def __lt__(self, other):
        raise Boom("lt")

    __hash__ = int.__hash__


class NoBytes:
    def to_bytes(self, *args):
        raise Boom("to_bytes")


class WrongBytes:
    def to_bytes(self, *args):
        return 5


class BigToBytes(int):
    def __abs__(self):
        return NoBytes()


class BigWrongBytes(int):
    def __abs__(self):
        return WrongBytes()


class BoolBomb:
    def __bool__(self):
        raise Boom("bool")


class BigLessBomb(int):
    def __lt__(self, other):
        return BoolBomb()

    __hash__ = int.__hash__


class BadText(str):
    def encode(self, *args, **kwargs):
        raise Boom("encode")


class WrongText(str):
    def encode(self, *args, **kwargs):
        return 5


class Pinned(BaseModel, frozen=True):
    value: Any = None


class BadIter(collections.abc.Iterable):
    def __iter__(self):
        return 5


class BadIterSet(frozenset):
    def __iter__(self):
        return 5


class NoRef:
    def to_ref(self):
        raise Boom("to_ref")


class BadStr:
    def __str__(self):
        raise Boom("str")


def moment_that_fails(mode: str) -> datetime.datetime:
    class Moment(datetime.datetime):
        @property
        def tzinfo(self):
            if mode == "tzinfo":
                raise Boom("tzinfo")
            return None

        def __sub__(self, other):
            if mode == "sub":
                raise Boom("sub")
            return super().__sub__(other)

    return Moment(2026, 1, 2)


SITES: list[Any] = []


def site(
    error: type[BaseException], name: str
) -> Callable[[Callable[[], Any]], Callable[[], Any]]:
    """Register one call site: `run` must raise `error`."""

    def register(run: Callable[[], Any]) -> Callable[[], Any]:
        SITES.append(pytest.param(run, error, id=name))
        return run

    return register


def add(name: str, error: type[BaseException], run: Callable[[], Any]) -> None:
    SITES.append(pytest.param(run, error, id=name))


# the rows of the table that call the code of the caller


@site(AttributeError, "a link without its ref")
def _link_without_its_ref():
    encode(Link.__new__(Link))


@site(Boom, "a method row that raises")
def _method_row_that_raises():
    class Secret(pydantic.SecretStr):
        def get_secret_value(self):
            raise Boom("secret")

    encode(Secret("x"))


@site(ValueError, "a callable row that raises")
def _callable_row_that_raises():
    released = memoryview(b"ab")
    released.release()
    encode(released)


@site(KeyError, "a conversion that raises")
def _conversion_that_raises():
    class Path(pathlib.PurePosixPath):
        def __str__(self) -> str:
            raise KeyError("boom")

    encode(Path("/a"))


@site(Boom, "a date whose year raises")
def _date_whose_year_raises():
    class Date(datetime.date):
        @property
        def year(self):
            raise Boom("year")

    encode(Date(2026, 1, 2))


@site(Boom, "a date whose month raises")
def _date_whose_month_raises():
    class Month(datetime.date):
        @property
        def month(self):
            raise Boom("month")

    encode(Month(2026, 1, 2))


@site(Boom, "a date whose day raises")
def _date_whose_day_raises():
    class Day(datetime.date):
        @property
        def day(self):
            raise Boom("day")

    encode(Day(2026, 1, 2))


@site(Boom, "an enum whose value raises")
def _enum_whose_value_raises():
    encode(BadEnum.A)


@site(Boom, "an address enum whose value raises")
def _address_enum_whose_value_raises():
    class Address(ipaddress.IPv4Address, enum.Enum):
        A = "1.2.3.4"

        @property
        def value(self):
            raise Boom("value")

    encode(Address.A)


@site(ModelError, "an address enum whose value is not a known type")
def _address_enum_whose_value_is_unknown():
    class Address(ipaddress.IPv4Address, enum.Enum):
        A = "1.2.3.4"

        @property
        def value(self):
            return BadStr()

    encode(Address.A)


@site(Boom, "an enum key whose value is not text")
def _enum_key_whose_value_is_not_text():
    class Colour(enum.Enum):
        A = 1

        @property
        def value(self):
            return BadStr()

    encode({Colour.A: 1})


@site(Boom, "an address whose class cannot be asked")
def _address_whose_class_cannot_be_asked():
    class Address(ipaddress.IPv4Address):
        @property
        def __class__(self):
            raise Boom("class")

    encode(Address("1.2.3.4"))


@site(Boom, "a root model whose root raises")
def _root_model_whose_root_raises():
    class Root(RootModel[int]):
        def __getattribute__(self, name):
            if name == "root":
                raise Boom("root")
            return super().__getattribute__(name)

    encode(Root(1))


@site(Boom, "a field that raises when it is read")
def _field_that_raises_when_it_is_read():
    class Plain(BaseModel):
        a: int = 1

        def __getattribute__(self, name):
            if name == "a":
                raise Boom("a")
            return super().__getattribute__(name)

    encode(Plain())


@site(AttributeError, "a field missing on the instance")
def _field_missing_on_the_instance():
    class Plain(BaseModel):
        a: int = 1

    model = Plain()
    del model.__dict__["a"]
    encode(model)


@site(Boom, "the extras of a model with a failing key")
def _extras_with_a_failing_key():
    model = OnlyExtras(z=1)
    model.__pydantic_extra__ = {BadKey(): 1}
    encode(model)


# keys


@site(Boom, "a key whose text raises")
def _key_whose_text_raises():
    encode({BadKey(): 1})


@site(Boom, "a key whose class cannot be asked")
def _key_whose_class_cannot_be_asked():
    encode({Wild(): 1})


@site(Boom, "an enum key whose value raises")
def _enum_key_whose_value_raises():
    encode({BadEnum.A: 1})


@site(Boom, "a snapshot key whose text raises")
def _snapshot_key_whose_text_raises():
    Snapshot.from_dict({BadKey(): 1})


# mappings, iterables and sets


@site(Boom, "a mapping whose items raises")
def _mapping_whose_items_raises():
    class Broken(Mapping):
        def __getitem__(self, key):
            raise KeyError(key)

        def __iter__(self):
            return iter(())

        def __len__(self):
            return 0

        def items(self):
            raise Boom("items")

    encode(Broken())


@site(Boom, "an iterable that raises part way")
def _iterable_that_raises_part_way():
    encode(fails_on_the_second())


@site(Boom, "an iterable inside a dict that raises part way")
def _iterable_in_a_dict_that_raises_part_way():
    encode({"k": fails_on_the_second()})


@site(Boom, "a set that raises part way")
def _set_that_raises_part_way():
    class Odd(frozenset):
        def __iter__(self):
            return fails_on_the_second()

    encode(Odd())


@site(Boom, "a datetime in a set whose replace raises")
def _datetime_in_a_set_whose_replace_raises():
    class Moment(datetime.datetime):
        def replace(self, *args, **kwargs):
            raise Boom("replace")

    encode(frozenset({Moment(2026, 1, 2)}))


@site(ModelError, "a set item that is not known")
def _set_item_that_is_not_known():
    class Odd:
        def __hash__(self):
            return 1

    encode(frozenset({Odd()}))


@site(Boom, "a set item that the custom encoder turns into a wild object")
def _set_item_turned_into_a_wild_object():
    encode(frozenset({1}), custom_encoders={int: lambda value: Wild()})


@site(TypeError, "an object whose iter gives no iterator")
def _object_whose_iter_gives_no_iterator():
    encode(BadIter())


@site(TypeError, "a set whose iter gives no iterator")
def _set_whose_iter_gives_no_iterator():
    encode(BadIterSet())


@site(Boom, "a frozen model with a failing item in a set")
def _frozen_model_with_a_failing_item_in_a_set():
    encode(frozenset({Pinned(value=BigAbs(2**70)), Pinned(value=0)}))


for big_name, big, big_error in [
    ("abs", BigAbs(2**70), Boom),
    ("bit_length", BigBitLength(2**70), Boom),
    ("lt", BigLess(-(2**70)), Boom),
    ("to_bytes", BigToBytes(2**70), Boom),
    ("wrong bytes", BigWrongBytes(2**70), TypeError),
]:
    add(
        f"a big int whose {big_name} fails in a set",
        big_error,
        lambda big=big: encode(frozenset({big})),
    )
    add(
        f"a big int whose {big_name} fails in a tuple in a set",
        big_error,
        lambda big=big: encode(frozenset({(big,), (0,)})),
    )

add(
    "a big int whose bit_length is not a number",
    TypeError,
    lambda: encode(frozenset({BigBitLengthText(2**70)})),
)
add(
    "a big int whose comparison raises while it is tested",
    Boom,
    lambda: encode(frozenset({BigLessBomb(-(2**70))})),
)
add(
    "a text whose encode raises in a set",
    Boom,
    lambda: encode(frozenset({BadText("\ud800")})),
)
add(
    "a text whose encode gives a wrong answer in a set",
    TypeError,
    lambda: encode(frozenset({WrongText("\ud800")})),
)
for mode in ("tzinfo", "sub"):
    add(
        f"a datetime whose {mode} fails in a set",
        Boom,
        lambda mode=mode: encode(frozenset({moment_that_fails(mode)})),
    )

# mappings with odd items


add(
    "a mapping whose items is not iterable",
    TypeError,
    lambda: encode(ItemsMapping(lambda: 5)),
)
add(
    "a mapping whose items are not pairs",
    TypeError,
    lambda: encode(ItemsMapping(lambda: [5])),
)
add(
    "a mapping whose pair is short",
    IndexError,
    lambda: encode(ItemsMapping(lambda: [("only a key",)])),
)
add(
    "a mapping whose pair is empty",
    IndexError,
    lambda: encode(ItemsMapping(lambda: [()])),
)
add(
    "a mapping whose items fail late",
    Boom,
    lambda: encode(ItemsMapping(pairs_that_fail)),
)
add(
    "a mapping whose key fails",
    Boom,
    lambda: encode(ItemsMapping(lambda: [(BadKey(), 1)])),
)

# filters and custom encoders

for filter_name, container_class in [
    ("late", Names),
    ("at once", NamesAtOnce),
]:
    add(
        f"a dump whose exclude fails {filter_name}",
        Boom,
        lambda cls=container_class: Encoder.dump(
            Described(n=1), exclude=cls(["n"])
        ),
    )


@site(Boom, "an exclude container that raises in iter")
def _exclude_container_that_raises():
    class Container(list):
        def __iter__(self):
            raise Boom("iter")

    Encoder.dump(Described(n=1), exclude=Container(["n"]))


@site(Boom, "custom encoders whose items raises")
def _custom_encoders_whose_items_raises():
    class Custom(dict):
        def items(self):
            raise Boom("items")

    encode(5, custom_encoders=Custom({int: lambda value: value}))


@site(TypeError, "a custom encoder keyed by a value that is not a class")
def _custom_encoder_keyed_by_a_value():
    encode(5, custom_encoders={"not a class": lambda value: value})


add(
    "custom encoders whose items is not iterable",
    TypeError,
    lambda: encode(1, custom_encoders=ItemsDict(lambda: 5)),
)
add(
    "custom encoders whose items are not pairs",
    TypeError,
    lambda: encode(1, custom_encoders=ItemsDict(lambda: [5])),
)
add(
    "custom encoders whose pair is short",
    IndexError,
    lambda: encode(1, custom_encoders=ItemsDict(lambda: [("only a type",)])),
)
add(
    "custom encoders whose pair is empty",
    IndexError,
    lambda: encode(1, custom_encoders=ItemsDict(lambda: [()])),
)


@site(Boom, "custom encoders whose items fail late")
def _custom_encoders_whose_items_fail_late():
    def pairs() -> Iterator[tuple[type, Any]]:
        yield (int, lambda value: value)
        raise Boom("items")

    encode(1, custom_encoders=ItemsDict(pairs))


# Decimal, Decimal128 and ObjectId from the driver

for given_name, given, given_error in [
    ("raises", Boom("tuple"), Boom),
    ("is a list", [0, (1,), 0], TypeError),
    ("is too short", (0,), IndexError),
    ("has no exponent", (0, (1,)), IndexError),
    ("has digits that are not a tuple", (0, 5, 0), TypeError),
    ("has a digit that is too big", (0, (300,), 0), OverflowError),
    ("has a sign that is not a number", (None, (1,), 0), TypeError),
    ("has a sign that is text", ("x", (1,), 0), TypeError),
]:
    add(
        f"a decimal whose parts {given_name}",
        given_error,
        lambda given=given: encode(FakeTuple(given)),
    )

for answer_name, answer, answer_error in [
    ("raises", Boom("bid"), Boom),
    ("is not bytes", "not bytes", TypeError),
]:
    add(
        f"a decimal128 whose bid {answer_name}, to a decimal",
        answer_error,
        lambda answer=answer: beanie_core.decimal128_to_decimal(
            BrokenBid(answer)
        ),
    )
    add(
        f"a decimal128 whose bid {answer_name}, in a snapshot",
        answer_error,
        lambda answer=answer: Snapshot.from_dict({"v": BrokenBid(answer)}),
    )
    add(
        f"an object id whose binary {answer_name}",
        answer_error,
        lambda answer=answer: Snapshot.from_dict(
            {"v": broken_object_id(answer)}
        ),
    )

add(
    "an object whose class cannot be asked, to a decimal",
    Boom,
    lambda: beanie_core.decimal128_to_decimal(Wild()),
)
add(
    "an object whose class cannot be asked, in a snapshot",
    Boom,
    lambda: Snapshot.from_dict({"v": Wild()}),
)


@site(Boom, "paths that fail while they are read")
def _paths_that_fail_while_they_are_read():
    snapshot = Snapshot.from_dict({"a": 1})

    def paths() -> Iterator[str]:
        yield "a"
        raise Boom("paths")

    snapshot.differing(snapshot, paths())


@site(Boom, "a custom encoder result that cannot be read in a snapshot")
def _custom_encoder_result_that_cannot_be_read():
    encode_tree(Holder(value=Tag()), True)


# the classes and the table that the module is given

for class_name in ("document", "root_model", "model", "mapping", "iterable"):

    def class_check_fails(class_name: str = class_name) -> None:
        class Hostile(HostileCheck):
            pass

        classes = native_classes()
        classes[class_name] = Hostile
        beanie_core.Encoder(_scalar_table(), classes, _describe).encode(
            object()
        )

    add(f"a class check that fails for {class_name}", Boom, class_check_fails)


@site(Boom, "a class check of an unknown class that fails")
def _class_check_that_fails():
    class Never(HostileCheck):
        pass

    classes = native_classes()
    classes["mapping"] = Never
    beanie_core.Encoder(_scalar_table(), classes, _describe).encode(object())


@site(Boom, "a row type whose check fails")
def _row_type_whose_check_fails():
    class Hostile(HostileCheck):
        pass

    beanie_core.Encoder(
        [(Hostile, "keep", None)], native_classes(), _describe
    ).encode(5)


def table_that_fails() -> Iterator[tuple[type, str, None]]:
    yield (int, "keep", None)
    raise Boom("rows")


for rows_name, make_rows, rows_error in [
    ("is empty", lambda: [()], IndexError),
    ("is short", lambda: [(int,)], IndexError),
    ("fails while it is read", table_that_fails, Boom),
]:
    add(
        f"a table whose row {rows_name}",
        rows_error,
        lambda make_rows=make_rows: beanie_core.Encoder(
            make_rows(), native_classes(), _describe
        ),
    )


# the description of a class: wrong, or cut short


def described_by(describe: Callable[[Any], Any]) -> Callable[[], Any]:
    return lambda: encoder_with(describe).encode(Described(n=1))


def describe_raises(cls: Any) -> Any:
    raise Boom("describe")


for description_name, describe, description_error in [
    ("raises", describe_raises, Boom),
    ("is not a tuple", lambda cls: "not a tuple", TypeError),
    ("is empty", lambda cls: (), IndexError),
    (
        "has a key that is not text",
        lambda cls: (5, "v", {}, {}, False),
        TypeError,
    ),
    (
        "has kinds that are not a dict",
        lambda cls: ("key", "v", [], {}, False),
        TypeError,
    ),
    (
        "has a kind field that is not text",
        lambda cls: ("key", "v", {5: "direct"}, {}, False),
        TypeError,
    ),
    (
        "has a kind that is not text",
        lambda cls: ("key", "v", {"n": 5}, {}, False),
        TypeError,
    ),
    (
        "has encoders that are not a mapping",
        lambda cls: ("key", "v", {}, 5, False),
        TypeError,
    ),
    ("stops after the key", lambda cls: ("key",), IndexError),
    ("stops after the second part", lambda cls: ("key", None), IndexError),
    ("stops after the third part", lambda cls: ("key", None, {}), IndexError),
    (
        "stops after the fourth part",
        lambda cls: ("key", None, {}, {}),
        IndexError,
    ),
    (
        "has a flag whose truth raises",
        lambda cls: ("key", None, {}, {}, BoolBomb()),
        Boom,
    ),
]:
    add(
        f"a description of a class that {description_name}",
        description_error,
        described_by(describe),
    )


# a dataclass: the check of the class and the fields that the module is given


@dataclasses.dataclass
class Plain:
    n: int = 1
    m: int = 2


def encoder_given(**given: Any) -> Any:
    classes = native_classes()
    classes.update(given)
    return beanie_core.Encoder(_scalar_table(), classes, _describe)


def dataclass_check(check: Any) -> Callable[[], Any]:
    return lambda: encoder_given(is_dataclass=check).encode(Plain())


def dataclass_fields(fields: Any) -> Callable[[], Any]:
    return lambda: encoder_given(fields=fields).encode(Plain())


def check_raises(candidate: Any) -> Any:
    raise Boom("is_dataclass")


def fields_raise(candidate: Any) -> Any:
    raise Boom("fields")


def fields_that_fail_late(candidate: Any) -> Iterator[tuple[str, None, bool]]:
    yield ("n", None, False)
    raise Boom("fields")


for check_name, check, check_error in [
    ("raises", check_raises, Boom),
    ("answers with a truth that raises", lambda candidate: BoolBomb(), Boom),
    ("is None", None, TypeError),
]:
    add(
        f"a dataclass check that {check_name}",
        check_error,
        dataclass_check(check),
    )

for fields_name, fields, fields_error in [
    ("raises", fields_raise, Boom),
    ("fail while they are read", fields_that_fail_late, Boom),
    ("are None", None, TypeError),
    ("are not given as a list", lambda candidate: None, TypeError),
    ("have an entry that is not a tuple", lambda candidate: [5], TypeError),
    ("have an entry with only a name", lambda candidate: [("n",)], IndexError),
    (
        "have an entry with no exclude flag",
        lambda candidate: [("n", None)],
        IndexError,
    ),
    (
        "have a name that is not text",
        lambda candidate: [(5, None, False)],
        TypeError,
    ),
    (
        "have an exclude flag that raises",
        lambda candidate: [("n", None, BoolBomb())],
        Boom,
    ),
    (
        "name a field the object does not have",
        lambda candidate: [("missing", None, False)],
        AttributeError,
    ),
    (
        "name one field twice",
        lambda candidate: [("n", "k", False), ("n", "k", False)],
        ValueError,
    ),
    (
        "have two fields with one alias",
        lambda candidate: [("n", "k", False), ("m", "k", False)],
        ValueError,
    ),
]:
    add(
        f"the fields of a dataclass that {fields_name}",
        fields_error,
        dataclass_fields(fields),
    )


# links and documents


add(
    "a link whose value cannot be asked",
    Boom,
    lambda: Encoder.dump(Linker.model_construct(link=Wild(), many=[])),
)
add(
    "a link without a ref",
    Boom,
    lambda: Encoder.dump(Linker.model_construct(link=NoRef(), many=[])),
)
add(
    "a list of links with one that has no ref",
    Boom,
    lambda: Encoder.dump(Linker.model_construct(link=None, many=[NoRef()])),
)
add(
    "a list of links that is not a list",
    TypeError,
    lambda: Encoder.dump(Linker.model_construct(link=None, many=5)),
)


@site(Boom, "a list of links that fails while it is read")
def _list_of_links_that_fails_while_it_is_read():
    def links() -> Iterator[Link[Target]]:
        yield Link(bson.DBRef("c", 1), Target)
        raise Boom("links")

    Encoder.dump(Linker.model_construct(link=None, many=links()))


def armed_document() -> IdFails:
    document = IdFails(n=1)
    ARMED.add(id(document))
    return document


add(
    "a document whose id fails in a dump",
    Boom,
    lambda: Encoder.dump(armed_document()),
)
add(
    "a document whose id fails in a snapshot",
    Boom,
    lambda: encode_tree(armed_document(), True),
)


@pytest.mark.parametrize("run, error", SITES)
async def test_a_failure_at_a_call_into_python_comes_out_unchanged(
    database, run, error
):
    try:
        with pytest.raises(error):
            run()
    finally:
        ARMED.clear()
    assert await Described.find_all().count() == 0


async def test_a_good_description_of_a_class_is_taken(database):
    encoded = encoder_with(_describe).encode(Described(n=1))
    assert encoded["n"] == 1
    assert await Described.find_all().count() == 0
