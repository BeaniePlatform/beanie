"""The array operators `All`, `ElemMatch` and `Size` and the bit operators
`BitsAllClear`, `BitsAllSet`, `BitsAnyClear` and `BitsAnySet`: the dictionary
each one compiles to and what `ElemMatch` refuses (docs/odm/operators.md)."""

import pytest
from pydantic import BaseModel

from beanie import Document
from beanie.exceptions import QueryError
from beanie.operators import (
    All,
    BitsAllClear,
    BitsAllSet,
    BitsAnyClear,
    BitsAnySet,
    ElemMatch,
    Size,
)
from tests.support.database import init

pytestmark = pytest.mark.feature


class Release(BaseModel):
    major_ver: int
    minor_ver: int
    build_ver: int


class Package(Document):
    releases: list[Release] = []


class Item(Document):
    name: str
    flags: int = 0
    nums: list[int] = []


@pytest.fixture
async def database():
    async with init(Item, Package) as database:
        yield database


def test_all_builds_an_all_expression(database):
    q = All(Item.nums, [1, 2, 3])
    assert q == {"nums": {"$all": [1, 2, 3]}}


def test_elem_match_builds_an_elem_match_expression(database):
    q = ElemMatch(Item.nums, {"a": "b"})
    assert q == {"nums": {"$elemMatch": {"a": "b"}}}


def test_size_builds_a_size_expression(database):
    q = Size(Item.nums, 4)
    assert q == {"nums": {"$size": 4}}


def test_elem_match_takes_keyword_conditions(database):
    q = ElemMatch(Package.releases, major_ver=7, minor_ver=1, build_ver=0)
    assert q == {
        "releases": {
            "$elemMatch": {"major_ver": 7, "minor_ver": 1, "build_ver": 0}
        }
    }


def test_elem_match_with_a_dict_and_keywords_is_refused(database):
    """Decision 728 A (Roman): the keywords used to be dropped, so the filter
    was wider than written (also in update_many and delete)."""
    with pytest.raises(QueryError) as caught:
        ElemMatch(Package.releases, {"major_ver": 7}, minor_ver=1)
    message = str(caught.value)
    assert "a dict or keyword conditions, not both" in message
    assert "'minor_ver'" in message
    assert caught.value.beanie_hint


def test_elem_match_with_an_empty_dict_and_keywords_is_refused_too(database):
    with pytest.raises(QueryError):
        ElemMatch(Package.releases, {}, minor_ver=1)


def test_elem_match_with_one_kind_of_condition_still_works(database):
    assert ElemMatch(Item.nums, {"a": 1}) == {"nums": {"$elemMatch": {"a": 1}}}
    assert ElemMatch(Item.nums, a=1) == {"nums": {"$elemMatch": {"a": 1}}}


def test_bits_all_clear_builds_its_expression(database):
    q = BitsAllClear(Item.flags, 5)
    assert q == {"flags": {"$bitsAllClear": 5}}


def test_bits_all_set_builds_its_expression(database):
    q = BitsAllSet(Item.flags, 6)
    assert q == {"flags": {"$bitsAllSet": 6}}


def test_bits_any_clear_builds_its_expression(database):
    q = BitsAnyClear(Item.flags, [0, 2])
    assert q == {"flags": {"$bitsAnyClear": [0, 2]}}


def test_bits_any_set_builds_its_expression(database):
    q = BitsAnySet(Item.flags, b"\x01")
    assert q == {"flags": {"$bitsAnySet": b"\x01"}}
