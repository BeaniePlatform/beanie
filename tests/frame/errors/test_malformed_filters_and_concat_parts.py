"""RED tests: a filter written with `$and`, `$or` or `$nor` that is not a list
of filters, and a part of `Concat` that is a list or a dictionary, are accepted
when the step is written and fail at run with `operation failed (code 2)` or
`(code 16702)`; the text of the server is only in `__cause__`. The page says
"A Frame checks a step when you write it" (docs/frame/errors.md). A step is
refused with the `QueryError` below."""

import pytest

from beanie import Document, agg
from beanie.exceptions import QueryError
from beanie.queries import Frame
from tests.support.database import init

pytestmark = pytest.mark.feature


class Basket(Document):
    owner: str
    spent: float = 0.0


@pytest.fixture
async def database():
    async with init(Basket) as database:
        yield database


@pytest.mark.usefixtures("database")
@pytest.mark.parametrize(
    "operator,value,got",
    [
        ("$and", {"owner": "a"}, "dict"),
        ("$or", 5, "int"),
        ("$nor", "a", "str"),
    ],
)
def test_a_logical_operator_without_a_list_is_refused_when_it_is_written(
    operator, value, got
):
    with pytest.raises(QueryError) as caught:
        Frame(Basket).filter({operator: value})
    assert str(caught.value) == (
        f"{operator} takes a list of filters, got {got}"
    )
    assert caught.value.beanie_hint == (
        f"Write a list of filters, for example "
        f"{{'{operator}': [{{'owner': 'a'}}, {{'spent': {{'$gt': 1}}}}]}}."
    )


@pytest.mark.usefixtures("database")
@pytest.mark.parametrize("operator", ["$and", "$or", "$nor"])
def test_a_part_that_is_not_a_filter_is_refused_when_it_is_written(operator):
    with pytest.raises(QueryError) as caught:
        Frame(Basket).filter({operator: [{"owner": "a"}, 3]})
    assert str(caught.value) == (
        f"every part of {operator} is a filter (a dictionary), got int"
    )
    assert caught.value.beanie_hint == (
        f"Write each part as a dictionary, for example "
        f"{{'{operator}': [{{'owner': 'a'}}, {{'spent': {{'$gt': 1}}}}]}}."
    )


@pytest.mark.parametrize(
    "part,got", [(["x", "y"], "list"), ({"kind": "x"}, "dict")]
)
def test_a_part_of_concat_that_is_not_text_is_refused_when_it_is_written(
    part, got
):
    with pytest.raises(QueryError) as caught:
        agg.Concat("owner", part)
    assert str(caught.value) == (
        f"a part of Concat is a text, a model field or an expression, got {got}"
    )
    assert caught.value.beanie_hint == (
        "Give each part as its own argument: Concat('a', 'b'); join a list "
        "first."
    )
