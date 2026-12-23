"""docs/odm/query-options.md, two sentences run on a real server first
(BEANI-2362: Q-F41 and F51): `sort`, `skip` and `limit` as arguments of a find
apply the cut, and a `hint` of `distinct()` is taken by MongoDB 8 and refused
by MongoDB 7 with the text the page quotes."""

from typing import Any

import pytest

from beanie import Document
from beanie.exceptions import QueryError
from tests.support.database import require_server_below, require_server_version
from tests.support.process import REPOSITORY

PAGE = REPOSITORY / "docs" / "odm" / "query-options.md"

OWN_NAMES = (
    "Among the names, a few are refused by Beanie itself, before the driver "
    "is reached, with a hint, because they have a place of their own: "
    "`lazy_parse` on a read"
)
DISTINCT_HINT = (
    "A `hint` in `distinct()` is passed to the server as it is. MongoDB 8 "
    "accepts it. MongoDB 7 does not take it: `distinct()` raises "
    "`QueryError` \"the database does not take the argument 'hint' of "
    'distinct() (server code 40415)", and the hint of the error '
    "(\"Check the name 'hint' in the documentation of MongoDB for "
    'distinct(), or remove it.") is the one for any name the server does '
    "not take: the name is right, the server is too old."
)


class Biscuit(Document):
    name: str
    price: float

    class Settings:
        name = "doc_qo_sentences_biscuit"


@pytest.fixture
async def biscuits(fresh: Any) -> Any:
    database = await fresh(Biscuit)
    await Biscuit.insert_many(
        [
            Biscuit(name=f"b{number}", price=float(number))
            for number in range(5)
        ]
    )
    return database


def text() -> str:
    return " ".join(PAGE.read_text(encoding="utf8").split())


async def test_sort_skip_and_limit_as_arguments_of_a_find_apply_the_cut(
    biscuits: Any,
):
    rows = await Biscuit.find(sort="-price", skip=1, limit=2).to_list()
    assert [row.name for row in rows] == ["b3", "b2"]
    assert "point to `sort()`, `skip()` and `limit()`" not in text()
    assert "The ones that its own methods set" not in text()
    assert OWN_NAMES in text()


async def test_a_hint_of_distinct_is_taken_by_mongodb_8(biscuits: Any):
    await require_server_version(biscuits.client, (8, 0))
    found = await Biscuit.find(hint=[("_id", 1)]).distinct("name")
    assert sorted(found) == ["b0", "b1", "b2", "b3", "b4"]
    assert DISTINCT_HINT in text()


async def test_a_hint_of_distinct_is_refused_by_mongodb_7(biscuits: Any):
    await require_server_below(biscuits.client, (8, 0))
    with pytest.raises(QueryError) as error:
        await Biscuit.find(hint=[("_id", 1)]).distinct("name")
    assert str(error.value).startswith(
        "the database does not take the argument 'hint' of distinct() "
        "(server code 40415)"
    )
    assert error.value.beanie_hint == (
        "Check the name 'hint' in the documentation of MongoDB for "
        "distinct(), or remove it."
    )
    assert DISTINCT_HINT in text()
