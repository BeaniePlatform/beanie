"""Sets are written as sorted lists: one fixed order for the encoded items,
in `encode`, `dump` and the snapshot. Items of different kinds come in the
order of their kinds, then by value; items that cannot be compared do not make
the sort raise."""

import datetime
import decimal
import itertools
import math
import random
import uuid
from collections.abc import Iterable
from typing import Any

import bson
import pytest
from pydantic import BaseModel, RootModel

from beanie import Document
from beanie._odm.state import encode_tree
from beanie._odm.utils.encoder import Encoder
from tests.support.database import init
from tests.support.encoded import same

pytestmark = pytest.mark.unit


def encode(value: Any, **options: Any) -> Any:
    return Encoder(**options).encode(value)


class Subset(set[Any]):
    pass


class Given(frozenset[Any]):
    """A set that gives the items it was given, in the order given, so that
    numbers that are equal for Python (an int and a float of the same value)
    can both be in it."""

    given: list[Any]

    def __new__(cls, items: Iterable[Any]) -> "Given":
        made = super().__new__(cls)
        made.given = list(items)
        return made

    def __iter__(self):
        return iter(self.given)


class PinnedPart(BaseModel, frozen=True):
    number: int = 1


class WideEntry(BaseModel, frozen=True):
    first: int = 0
    second: int = 0


class NarrowEntry(BaseModel, frozen=True):
    first: int = 0


class Wrapper(BaseModel, frozen=True):
    inner: Any = None


class Leaf(BaseModel, frozen=True):
    number: int = 0


class Holder(BaseModel):
    names: set[str] = set()
    numbers: frozenset[int] = frozenset()


class Count(RootModel[int], frozen=True):
    pass


class HashedRegex(bson.Regex[str]):
    def __hash__(self) -> int:
        return hash(self.pattern)


class Angry:
    def __init__(self, number: int) -> None:
        self.number = number

    def __lt__(self, other: Any) -> bool:
        raise RuntimeError("no order")

    def __hash__(self) -> int:
        return self.number


class Basket(Document):
    tags: set[str] = set()
    ids: frozenset[int] = frozenset()

    class Settings:
        use_state_management = True


@pytest.fixture
async def database():
    async with init(Basket) as database:
        yield database


@pytest.mark.parametrize(
    "value, expected",
    [
        ({3, 1, 2}, [1, 2, 3]),
        ({"b", "a", "c"}, ["a", "b", "c"]),
        ({"b", 2, None, "a", 1.5}, [None, 1.5, 2, "a", "b"]),
        (set(), []),
        (frozenset(), []),
        ({(2, "x"), (1, "y")}, [[1, "y"], [2, "x"]]),
        (
            {datetime.date(2026, 1, 2), datetime.date(2025, 5, 1)},
            [datetime.datetime(2025, 5, 1), datetime.datetime(2026, 1, 2)],
        ),
        ([3, 1, 2], [3, 1, 2]),
        ((3, 1, 2), [3, 1, 2]),
        (frozenset({"y", "x"}), ["x", "y"]),
    ],
)
def test_the_examples_of_the_table(value, expected):
    assert same(encode(value), expected)


def test_uuids_are_ordered_by_their_bytes():
    low, high = uuid.UUID(int=1), uuid.UUID(int=2**100)
    result = encode(frozenset({high, low}))
    assert result == [
        bson.Binary.from_uuid(low),
        bson.Binary.from_uuid(high),
    ]


def test_a_subclass_of_set_is_sorted_too():
    assert encode(Subset({3, 1, 2})) == [1, 2, 3]


def test_one_item_of_each_group_comes_out_in_the_order_of_the_groups():
    items = {
        PinnedPart(),  # a map
        (1, 2),  # a list
        datetime.datetime(2026, 1, 1),
        bson.ObjectId("5eb7cf5a86d9755df3a6c593"),
        b"\x01",  # a Binary
        "text",
        decimal.Decimal("1.5"),  # a Decimal128
        7,
        True,
        None,
    }
    result = encode(items)
    assert result == [
        None,
        True,
        7,
        bson.Decimal128("1.5"),
        "text",
        bson.Binary(b"\x01", 0),
        bson.ObjectId("5eb7cf5a86d9755df3a6c593"),
        datetime.datetime(2026, 1, 1),
        [1, 2],
        {"number": 1},
    ]


def test_bool_false_before_true_and_numbers_by_value():
    assert encode({True, False}) == [False, True]
    assert encode({3, 2.5, -1, 10**30, -(10**30), 2**63}) == [
        -(10**30),
        -1,
        2.5,
        3,
        2**63,
        10**30,
    ]


def test_nan_last_negative_zero_first_and_an_int_before_a_float():
    result = encode(Given([math.nan, 1.0, 1, 0.0, -0.0, 0, 2]))
    kinds = [(type(item), math.copysign(1, item)) for item in result[:4]]
    assert kinds == [(int, 1.0), (float, -1.0), (float, 1.0), (int, 1.0)]
    assert [type(item) for item in result[3:5]] == [int, float]
    assert result[3] == 1
    assert result[5] == 2
    assert math.isnan(result[6])


def test_texts_by_code_point_and_a_text_with_bad_utf8_after_the_good_ones():
    result = encode({"b", "a", "\ud800", "\U00010000", "\uffff"})
    assert result == ["a", "b", "\uffff", "\U00010000", "\ud800"]


def test_binary_by_subtype_then_bytes_and_lists_item_by_item():
    assert encode(
        {bson.Binary(b"b", 0), bson.Binary(b"a", 5), bson.Binary(b"a", 0)}
    ) == [bson.Binary(b"a", 0), bson.Binary(b"b", 0), bson.Binary(b"a", 5)]
    assert encode({(1, 2), (1,), (1, 1), (0, 9)}) == [
        [0, 9],
        [1],
        [1, 1],
        [1, 2],
    ]


def test_datetimes_by_the_instant_with_a_naive_one_as_utc():
    plus_two = datetime.timezone(datetime.timedelta(hours=2))
    early = datetime.datetime(2026, 1, 1, 10, tzinfo=plus_two)
    naive = datetime.datetime(2026, 1, 1, 9)
    late = datetime.datetime(2026, 1, 1, 12, tzinfo=datetime.UTC)
    result = encode({late, naive, early})
    assert result[0] == early  # 08:00 UTC
    assert result[1] == naive  # 09:00 UTC
    assert result[2] == late


def test_maps_fewer_keys_first_then_by_keys_and_values():
    result = encode(
        {
            WideEntry(first=2),
            WideEntry(first=1, second=5),
            NarrowEntry(first=9),
            WideEntry(first=1),
        }
    )
    assert result == [
        {"first": 9},
        {"first": 1, "second": 0},
        {"first": 1, "second": 5},
        {"first": 2, "second": 0},
    ]


def test_a_set_of_objects_that_cannot_be_ordered_does_not_raise():
    first = HashedRegex("a", "i")
    second = HashedRegex("a", "m")
    result = encode({first, second})
    assert sorted(item.flags for item in result) == sorted(
        [first.flags, second.flags]
    )

    angry = encode({Angry(1), Angry(2)}, custom_encoders={Angry: lambda v: v})
    assert len(angry) == 2


def test_objects_of_one_type_are_ordered_by_less_than_when_it_works():
    first, second = bson.Timestamp(1, 5), bson.Timestamp(1, 2)
    assert encode({first, second}) == [second, first]
    third, fourth, fifth = (
        bson.Timestamp(1, 7),
        bson.Timestamp(1, 5),
        bson.Timestamp(1, 6),
    )
    assert encode(Given([third, fourth, fifth])) == [fourth, fifth, third]


def test_a_set_in_a_dict_a_model_and_a_list_is_sorted():
    holder = Holder(names={"z", "a"}, numbers=frozenset({3, 1}))
    assert encode(holder) == {"names": ["a", "z"], "numbers": [1, 3]}
    assert encode({"k": {2, 1}, "l": [{4, 3}], "n": {"d": {6, 5}}}) == {
        "k": [1, 2],
        "l": [[3, 4]],
        "n": {"d": [5, 6]},
    }


def test_a_set_that_holds_sets_is_sorted_at_every_level():
    value = frozenset({frozenset({3, 1}), frozenset({2}), frozenset()})
    assert encode(value) == [[], [1, 3], [2]]


def test_a_custom_encoder_for_set_replaces_the_rule():
    def as_is(value):
        return sorted(value, reverse=True)

    assert encode({1, 2, 3}, custom_encoders={set: as_is}) == [3, 2, 1]


def test_equal_sets_built_in_other_orders_are_the_same():
    words = [f"w{n}" for n in range(30)]
    first = set(words)
    second = set(reversed(words))
    assert encode(first) == encode(second) == sorted(words)


def test_a_set_field_is_sorted_in_both_outputs(database):
    document = Basket(
        id=bson.ObjectId(), tags={"b", "a"}, ids=frozenset({2, 1})
    )
    assert Encoder.dump(document)["tags"] == ["a", "b"]
    tree = encode_tree(document, True).to_dict()
    assert tree["tags"] == ["a", "b"]
    assert tree["ids"] == [1, 2]
    assert Encoder.dump(document)["ids"] == [1, 2]


def big_numbers() -> list[Any]:
    two63 = 2**63
    ints = [two63 - 2, two63 - 1, two63, two63 + 1, two63 + 2, 2**64, -(2**64)]
    ints += [-two63 - 1, -two63, -two63 + 1, -two63 + 2, 10**30, -(10**30)]
    floats = [float(two63), -float(two63), float(2**64), 2.0**100]
    floats += [
        math.nextafter(float(two63), 0.0),
        math.nextafter(float(two63), math.inf),
        math.nextafter(-float(two63), 0.0),
        math.nextafter(-float(two63), -math.inf),
    ]
    floats += [0.0, -0.0, 0.5, -0.5, 1e300, -1e300]
    return [*ints, *floats, 0, 1, -1]


def near_the_ends(generator: random.Random) -> list[Any]:
    centers = [2**63, 2**64, -(2**63), 2**53, 2**100]
    values: list[Any] = []
    for _ in range(100):
        near = generator.choice(centers) + generator.randint(-3, 3)
        values.append(generator.choice([near, float(near)]))
    return values


def number_key(value: Any) -> tuple[Any, int, float]:
    if isinstance(value, float):
        return (value, 1, math.copysign(1.0, value))
    return (value, 0, 0.0)


@pytest.mark.parametrize(
    "source, seed, rounds",
    [(lambda generator: big_numbers(), 7, 300), (near_the_ends, 11, 40)],
    ids=["around two to the 63rd", "random near the ends of the ranges"],
)
def test_numbers_around_the_ends_of_the_ranges_are_in_exact_order(
    source, seed, rounds
):
    generator = random.Random(seed)
    for _ in range(rounds):
        values = source(generator)
        expected = sorted(values, key=number_key)
        given = values[:]
        generator.shuffle(given)
        result = encode(Given(given))
        assert [number_key(item) for item in result] == [
            number_key(item) for item in expected
        ]
        assert [type(item) for item in result] == [
            type(item) for item in expected
        ]


def test_two_items_of_the_same_group_are_ordered():
    first, second = (
        bson.ObjectId("5eb7cf5a86d9755df3a6c593"),
        bson.ObjectId("5eb7cf5a86d9755df3a6c594"),
    )
    assert encode(Given([second, first])) == [first, second]
    two, ten = decimal.Decimal("2"), decimal.Decimal("10")
    by_bytes = sorted(
        [bson.Decimal128(two), bson.Decimal128(ten)],
        key=lambda value: value.bid,
    )
    assert encode(Given([ten, two])) == by_bytes
    assert encode(Given(["\ud801", "\ud800"])) == ["\ud800", "\ud801"]
    assert encode(Given([None, None])) == [None, None]
    assert encode(Given([(1, 2), (1, 2)])) == [[1, 2], [1, 2]]


def test_equal_maps_stay_together_and_other_maps_come_in_order():
    result = encode(Given([Leaf(number=2), Leaf(number=1), Leaf(number=2)]))
    assert result == [{"number": 1}, {"number": 2}, {"number": 2}]


def test_nans_and_infinities_stand_where_the_order_puts_them():
    nan = math.nan
    assert [
        repr(item)
        for item in encode(
            Given([nan, 5, nan, -math.inf, math.inf, 2**70, 1.5])
        )
    ] == ["-inf", "1.5", "5", "1180591620717411303424", "inf", "nan", "nan"]
    assert [repr(item) for item in encode(Given([1.5, nan, 3, nan, 0.5]))] == [
        "0.5",
        "1.5",
        "3",
        "nan",
        "nan",
    ]
    assert encode(Given([math.inf, -(2**70), -math.inf, 2**70])) == [
        -math.inf,
        -(2**70),
        2**70,
        math.inf,
    ]


def test_every_item_of_a_set_gives_one_value_also_a_root_model_or_none():
    assert encode(frozenset({Count(3), Count(1)})) == [1, 3]
    assert encode(
        frozenset({1, 2}), custom_encoders={int: lambda value: None}
    ) == [None, None]
    assert encode(
        frozenset({"a", 5}), custom_encoders={str: lambda v: None}
    ) == [None, 5]


@pytest.mark.parametrize("year", [1970, 2026, 9999])
def test_datetimes_one_microsecond_apart_are_ordered_in_every_input_order(
    year,
):
    base = datetime.datetime(year, 6, 1, 12, 0, 0)
    moments = [base + datetime.timedelta(microseconds=n) for n in (1, 2, 3)]
    answers = {
        tuple(item.microsecond for item in encode(Given(order)))
        for order in itertools.permutations(moments)
    }
    assert answers == {(1, 2, 3)}


def test_an_aware_and_a_naive_datetime_of_the_same_instant_are_equal():
    plus_two = datetime.timezone(datetime.timedelta(hours=2))
    aware = datetime.datetime(9999, 1, 1, 12, tzinfo=plus_two)
    naive = datetime.datetime(9999, 1, 1, 10)
    later = datetime.datetime(9999, 1, 1, 10, 0, 0, 1)
    result = encode(Given([later, aware, naive]))
    assert result[2] == later


@pytest.mark.parametrize("levels", [10, 80, 100, 800])
def test_nested_values_that_differ_only_at_the_bottom_have_one_order(levels):
    def deep(last: int) -> tuple[Any, ...]:
        value: tuple[Any, ...] = (last,)
        for _ in range(levels):
            value = (value,)
        return value

    items = [deep(3), deep(1), deep(2)]
    answers = set()
    for order in itertools.permutations(items):
        result = encode(Given(order))
        bottoms = []
        for item in result:
            for _ in range(levels):
                item = item[0]
            bottoms.append(item[0])
        answers.add(tuple(bottoms))
    assert answers == {(1, 2, 3)}


def test_a_value_nested_deeper_than_the_order_looks_does_not_break_it():
    def deep(last: int, make: Any) -> Any:
        value = make([last])
        for _ in range(80):
            value = make([value])
        return value

    result = encode(
        Given([deep(2, tuple), deep(1, tuple), bson.DBRef("c", 1)])
    )
    assert result == [deep(1, list), deep(2, list), bson.DBRef("c", 1)]
    assert same(result[0], deep(1, list))
    assert result[-1] == bson.DBRef("c", 1)


def test_maps_nested_deep_are_ordered_by_what_differs_at_the_bottom():
    def deep(last: int) -> Wrapper | Leaf:
        value: Wrapper | Leaf = Leaf(number=last)
        for _ in range(60):
            value = Wrapper(inner=value)
        return value

    first, second = deep(1), deep(2)
    assert encode(Given([second, first])) == encode(Given([first, second]))
