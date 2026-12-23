"""What `paginate()` refuses, and with which error: a limit or a skip that is
not a whole number in range, two modes at once, a cursor that is damaged or
made for another sort, and an `after` that finds no document
(docs/odm/pagination.md, "Errors")."""

import base64
import json
from typing import Any

import pytest

from beanie import Document
from beanie.exceptions import (
    AnchorNotFoundError,
    BeanieError,
    CursorError,
    QueryError,
)
from tests.support.database import init

pytestmark = pytest.mark.feature


class Row(Document):
    name: str
    shelf: str = "a"
    code: int = 0


class Soft(Document):
    name: str

    class Settings:
        use_soft_delete = True


@pytest.fixture
async def database():
    async with init(Row, Soft) as database:
        for name, shelf in (("a", "x"), ("b", "x"), ("c", "y"), ("d", "y")):
            await Row(name=name, shelf=shelf, code=ord(name)).insert()
        yield database


# ------------------------------------------------------- limit and skip


@pytest.mark.parametrize(
    "limit", ["2", 2.5, None, True, [1], 2**63 - 1, 2**63, 0, -1]
)
async def test_a_limit_that_is_no_whole_number_in_range_is_a_query_error(
    database, limit
):
    with pytest.raises(QueryError) as caught:
        await Row.find().paginate(limit=limit)

    assert caught.value.beanie_hint
    assert "limit" in str(caught.value)


@pytest.mark.parametrize("skip", ["1", 1.5, True, [1], -1])
async def test_a_skip_that_is_no_whole_number_is_a_query_error(database, skip):
    with pytest.raises(QueryError) as caught:
        await Row.find().paginate(limit=2, skip=skip)

    assert caught.value.beanie_hint
    assert "skip" in str(caught.value)


async def test_the_largest_limit_still_works(database):
    page = await Row.find().sort("name").paginate(limit=2**63 - 2)

    assert [row.name for row in page.items] == ["a", "b", "c", "d"]


def test_errors_are_beanie_errors():
    assert issubclass(CursorError, BeanieError)
    assert issubclass(AnchorNotFoundError, BeanieError)


# ---------------------------------------------------------- two modes


async def test_the_modes_exclude_each_other(database):
    with pytest.raises(QueryError):
        await Row.find().paginate(limit=2, skip=1, cursor="x")
    with pytest.raises(QueryError):
        await Row.find().paginate(limit=2, cursor="x", after="y")
    with pytest.raises(QueryError):
        await Row.find().paginate(limit=2, skip=1, after="y")


# ------------------------------------------------------------- cursors


async def test_a_cursor_of_another_sort_is_refused(database):
    first = await Row.find().sort("code").paginate(limit=2)

    with pytest.raises(CursorError):
        await Row.find().sort("name").paginate(limit=2, cursor=first.next)


async def test_garbage_is_not_a_cursor(database):
    with pytest.raises(CursorError):
        await Row.find().sort("name").paginate(limit=2, cursor="not-a-cursor")


def encode(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


def cursor_of(
    sort: Any = (("code", 1), ("_id", 1)), values: Any = None
) -> str:
    return encode(json.dumps({"sort": sort, "values": values}))


async def test_a_good_cursor_is_read(database):
    page = (
        await Row.find()
        .sort("code")
        .paginate(limit=2, cursor=cursor_of(values=[1, 2]))
    )

    assert [row.name for row in page.items] == ["a", "b"]


@pytest.mark.parametrize(
    "cursor",
    [
        pytest.param("!!!not base64!!!", id="not_base64"),
        pytest.param(encode("not json"), id="not_json"),
        pytest.param(encode("[1, 2]"), id="json_list"),
        pytest.param(encode("5"), id="json_number"),
        pytest.param(cursor_of(values=5), id="values_a_number"),
        pytest.param(cursor_of(values="ab"), id="values_a_string"),
        pytest.param(cursor_of(values={"a": 1}), id="values_a_dict"),
        pytest.param(cursor_of(values=None), id="values_none"),
        pytest.param(
            cursor_of(values=[{"$regex": "x"}, 1]), id="a_regular_expression"
        ),
        pytest.param(cursor_of(values=[{"$code": "x"}, 1]), id="a_code_value"),
        pytest.param(
            cursor_of(values=[{"code": 1}, 1]), id="a_document_value"
        ),
        pytest.param(cursor_of(sort=5, values=[1, 2]), id="sort_a_number"),
        pytest.param(cursor_of(sort=[[1, 2]], values=[1]), id="sort_odd"),
        pytest.param(cursor_of(values=[1]), id="wrong_length"),
        pytest.param(
            cursor_of(values=[{"$date": 9e30}, 1]), id="huge_date_value"
        ),
        pytest.param(
            cursor_of(values=[{"$date": {"$numberLong": "9" * 30}}, 1]),
            id="huge_date_long",
        ),
        pytest.param(
            cursor_of(values=[{"$numberLong": "x"}, 1]), id="bad_long"
        ),
        pytest.param(
            cursor_of(values=[{"$numberDecimal": "zz"}, 1]), id="bad_decimal"
        ),
        pytest.param(cursor_of(values=[{"$oid": "zz"}, 1]), id="bad_oid"),
        pytest.param(
            encode('{"sort":' + "[" * 5000 + '"values":[1,2]}'),
            id="nested_5000_deep",
        ),
        pytest.param(encode("\xff\xfe"), id="not_utf8_text"),
        pytest.param("", id="empty"),
    ],
)
async def test_a_broken_cursor_is_an_invalid_cursor(database, cursor):
    """A cursor comes from a client: whatever it holds, reading it gives a
    `CursorError`, never a Python or driver error."""
    with pytest.raises(CursorError):
        await Row.find().sort("code").paginate(limit=2, cursor=cursor)


# --------------------------------------------------------------- after


async def test_after_a_deleted_document_is_an_error(database):
    first = await Row.find().sort("code").paginate(limit=3)
    last = first.items[-1]
    await last.delete()

    with pytest.raises(AnchorNotFoundError):
        await Row.find().sort("code").paginate(limit=3, after=last.id)


async def test_after_a_row_outside_the_query_is_not_found_like_a_missing_id(
    database,
):
    outside = await Row.find_one(Row.name == "c")
    assert outside is not None
    query = Row.find(Row.shelf == "x").sort("name")

    with pytest.raises(AnchorNotFoundError):
        await query.paginate(limit=1, after=outside.id)


async def test_after_a_row_of_the_query_still_works(database):
    inside = await Row.find_one(Row.name == "a")
    assert inside is not None

    page = await (
        Row.find(Row.shelf == "x")
        .sort("name")
        .paginate(limit=5, after=inside.id)
    )

    assert [row.name for row in page.items] == ["b"]


async def test_after_a_row_marked_deleted_is_not_found_like_a_missing_id(
    database,
):
    gone = await Soft(name="a").insert()
    await Soft(name="b").insert()
    await gone.delete()

    with pytest.raises(AnchorNotFoundError):
        await Soft.find().sort("name").paginate(limit=1, after=gone.id)
