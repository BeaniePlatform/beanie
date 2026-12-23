"""`FieldRef.__getitem__` refuses negative integer positions and string keys
that are empty, contain a dot, or start with `$`, raising `QueryError` with a
clear error message and a helpful hint."""

import pytest

from beanie import Document
from beanie.exceptions import QueryError
from beanie.fields import FieldRef
from tests.support.database import init

pytestmark = pytest.mark.feature


class Order(Document):
    items: list[str] = []
    tags: dict[str, str] = {}


def _assert_negative_index_error(error: QueryError, index: int) -> None:
    message = str(error)
    hint = error.beanie_hint
    assert str(index) in message
    assert "negative" in message.lower() or "non-negative" in message.lower()
    assert "0" in hint or "non-negative" in hint.lower()


def _assert_dotted_key_error(error: QueryError, key: str) -> None:
    message = str(error)
    hint = error.beanie_hint
    assert key in message
    assert "." in message or "dot" in message.lower()
    assert "." in hint or "dot" in hint.lower()


def _assert_dollar_key_error(error: QueryError, key: str) -> None:
    message = str(error)
    hint = error.beanie_hint
    assert key in message
    assert "$" in message
    assert "$" in hint


def _assert_empty_key_error(error: QueryError) -> None:
    message = str(error)
    hint = error.beanie_hint
    assert "empty" in message.lower()
    assert "key" in hint.lower() or "non-empty" in hint.lower()


@pytest.mark.parametrize("index", [-1, -10])
async def test_negative_integer_subscript_is_refused_with_query_error_and_hint(
    index: int,
) -> None:
    async with init(Order):
        with pytest.raises(QueryError) as caught:
            _ = Order.items[index]

    _assert_negative_index_error(caught.value, index)


@pytest.mark.parametrize("key", ["first.second", ".", ".leading", "trailing."])
async def test_dotted_string_key_subscript_is_refused_with_query_error_and_hint(
    key: str,
) -> None:
    async with init(Order):
        with pytest.raises(QueryError) as caught:
            _ = Order.tags[key]

    _assert_dotted_key_error(caught.value, key)


@pytest.mark.parametrize("key", ["$gt", "$", "$set"])
async def test_dollar_prefixed_string_key_subscript_is_refused_with_query_error_and_hint(
    key: str,
) -> None:
    async with init(Order):
        with pytest.raises(QueryError) as caught:
            _ = Order.tags[key]

    _assert_dollar_key_error(caught.value, key)


async def test_empty_string_key_subscript_is_refused_with_query_error_and_hint() -> (
    None
):
    async with init(Order):
        with pytest.raises(QueryError) as caught:
            _ = Order.tags[""]

    _assert_empty_key_error(caught.value)


def test_raw_field_ref_also_refuses_invalid_subscripts() -> None:
    items_ref = FieldRef("items")
    tags_ref = FieldRef("tags")

    with pytest.raises(QueryError) as neg_err:
        _ = items_ref[-1]
    _assert_negative_index_error(neg_err.value, -1)

    with pytest.raises(QueryError) as dot_err:
        _ = tags_ref["first.second"]
    _assert_dotted_key_error(dot_err.value, "first.second")

    with pytest.raises(QueryError) as dollar_err:
        _ = tags_ref["$set"]
    _assert_dollar_key_error(dollar_err.value, "$set")

    with pytest.raises(QueryError) as empty_err:
        _ = tags_ref[""]
    _assert_empty_key_error(empty_err.value)


async def test_valid_subscripts_still_resolve() -> None:
    async with init(Order):
        assert str(Order.items[0]) == "items.0"
        assert str(Order.items[2]) == "items.2"
        assert str(Order.tags["primary"]) == "tags.primary"
        assert str(Order.tags["usd$"]) == "tags.usd$"
