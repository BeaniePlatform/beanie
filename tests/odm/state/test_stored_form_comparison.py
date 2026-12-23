"""The state compares values the way MongoDB stores them: the stored type
counts, not Python equality. An int 1 to a double 1.0 is a change
(`save_changes` writes it), a plain int 5 to a `bson.Int64(5)` is a change
(int32 vs int64), a Decimal128 1.0 against 1.00 is a change, NaN equals NaN
(a storage library: a document with NaN must not look changed forever). Values
that are different in Python but the same in the database are not a change."""

import datetime
import decimal
import enum
from typing import Any

import pytest
from bson import Int64, ObjectId

from beanie import Document
from beanie.fields import PydanticObjectId
from tests.support.database import init

pytestmark = pytest.mark.contract


class Color(enum.StrEnum):
    RED = "red"


class Level(enum.IntEnum):
    ONE = 1


class Reading(Document):
    value: Any = None

    class Settings:
        use_state_management = True


@pytest.fixture
async def database():
    async with init(Reading) as database:
        yield database


def _tracked(value):
    doc = Reading(id=ObjectId(), value=value)
    doc.beanie_state.snapshot()
    return doc


def _nan():
    return float("nan")


CHANGED = [
    pytest.param(1, 1.0, id="int-to-float"),
    pytest.param(1.0, 1, id="float-to-int"),
    pytest.param(True, 1, id="bool-to-int"),
    pytest.param(1, True, id="int-to-bool"),
    pytest.param(Int64(5), 5, id="int64-to-int"),
    pytest.param(5, Int64(5), id="int-to-int64"),
    pytest.param(0.0, -0.0, id="zero-to-negative-zero"),
    pytest.param(
        decimal.Decimal("1.0"), decimal.Decimal("1.00"), id="decimal-scale"
    ),
    pytest.param(1, "1", id="int-to-str"),
    pytest.param(None, 0, id="none-to-zero"),
    pytest.param([1, 2], [1, 2.0], id="list-element-type"),
    pytest.param({"a": 1}, {"a": 1.0}, id="dict-value-type"),
]

UNCHANGED = [
    pytest.param(5, 5, id="same-int"),
    pytest.param("a", "a", id="same-str"),
    pytest.param(1.5, 1.5, id="same-float"),
    pytest.param(Int64(5), Int64(5), id="same-int64"),
    pytest.param(_nan(), _nan(), id="nan-equals-nan"),
    pytest.param([1, 2], [1, 2], id="same-list"),
    pytest.param({"a": {"b": 1}}, {"a": {"b": 1}}, id="same-nested"),
    pytest.param(
        decimal.Decimal("1.25"), decimal.Decimal("1.25"), id="same-decimal"
    ),
    pytest.param(
        datetime.datetime(2026, 1, 1, 12, 0, 0),
        datetime.datetime(2026, 1, 1, 12, 0, 0),
        id="same-datetime",
    ),
]


@pytest.mark.parametrize("old, new", CHANGED)
def test_a_change_of_the_stored_type_or_value_is_a_change(database, old, new):
    doc = _tracked(old)
    assert not doc.beanie_state.is_changed
    doc.value = new
    assert doc.beanie_state.is_changed
    changes = doc.beanie_state.changes()
    assert list(changes) == ["value"] or all(
        key.startswith("value.") for key in changes
    )


@pytest.mark.parametrize("old, new", UNCHANGED)
def test_an_equal_stored_value_is_not_a_change(database, old, new):
    doc = _tracked(old)
    doc.value = new
    assert not doc.beanie_state.is_changed
    assert doc.beanie_state.changes() == {}


def test_the_new_value_keeps_its_type_in_the_changes(database):
    doc = _tracked(1)
    doc.value = 1.0
    changes = doc.beanie_state.changes()
    assert changes == {"value": 1.0}
    assert type(changes["value"]) is float


def test_a_nested_type_change_is_reported_with_its_dotted_path(database):
    doc = _tracked({"a": 1, "b": 2})
    doc.value = {"a": 1.0, "b": 2}
    assert doc.beanie_state.changes() == {"value.a": 1.0}


def test_a_different_datetime_is_a_change(database):
    first = datetime.datetime(2026, 1, 1, 12, 0, 0)
    doc = _tracked(first)
    doc.value = first + datetime.timedelta(seconds=1)
    assert doc.beanie_state.is_changed


def test_changed_paths_sees_a_type_change(database):
    doc = _tracked(1)
    doc.value = 1.0
    assert doc.beanie_state.changed_paths(["value"]) == {"value"}


def test_the_snapshot_keeps_the_stored_type(database):
    doc = _tracked(1)
    doc.value = 1.0
    doc.beanie_state.snapshot()
    saved = doc.beanie_state.saved_state
    assert saved is not None
    assert type(saved["value"]) is float


# values that are different in Python but the same in the database: not a
# change for the state and not a change made by a hook
SAME_IN_THE_DATABASE = [
    ([1, 2], (1, 2)),
    ("red", Color.RED),
    (1, Level.ONE),
    (
        ObjectId("5eb7cf5a86d9755df3a6c593"),
        PydanticObjectId("5eb7cf5a86d9755df3a6c593"),
    ),
    (datetime.datetime(2026, 1, 2), datetime.date(2026, 1, 2)),
    ({"a": 1, "b": 2}, {"b": 2, "a": 1}),
]

# values that look alike but are stored as another type or value
DIFFERENT_IN_THE_DATABASE = [
    (True, 1),
    (1, Int64(1)),
    (1, 1.0),
    (1.0, decimal.Decimal("1.0")),
    (1, decimal.Decimal("1")),
    ("1", 1),
    (0.0, -0.0),
    (decimal.Decimal("1.0"), decimal.Decimal("1.00")),
    (None, 0),
    (1, None),
]


def _state_changed(first, second):
    document = Reading(id=PydanticObjectId(), value=first)
    document.beanie_state.snapshot()
    document.value = second
    return document.beanie_state.is_changed


@pytest.mark.parametrize("first, second", SAME_IN_THE_DATABASE)
def test_a_value_stored_the_same_is_not_a_change(database, first, second):
    assert _state_changed(first, second) is False
    assert _state_changed(second, first) is False


@pytest.mark.parametrize("first, second", DIFFERENT_IN_THE_DATABASE)
def test_a_value_stored_differently_is_a_change(database, first, second):
    assert _state_changed(first, second) is True
    assert _state_changed(second, first) is True
