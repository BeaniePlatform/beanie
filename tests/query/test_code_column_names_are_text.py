"""A step that takes the name of a column refuses a value that is not text
(a number, `None`, a list, a window), as `sort` and `limit` already do: the
reader must not write the text of the value (`"$None"`, the repr of a window
object) into the pipeline as a field name. The steps below
once wrote it, and the pipeline then read a field that no document has, so the
answer was empty or the server failed late."""

import pytest

from beanie.exceptions import QueryError
from beanie.platform.explore._code import read_code

pytestmark = pytest.mark.unit

WINDOW = 'Sum("amount").over(window="all")'


@pytest.mark.parametrize(
    "source",
    [
        'frame("orders").top(5)',
        'frame("orders").top(None)',
        'frame("orders").describe(5)',
        'frame("orders").describe(["plan"])',
        'frame("orders").unique(5)',
        'frame("orders").distinct(5)',
        'frame("orders").drop_nulls(5)',
        f'frame("orders").group_by(kind={WINDOW}).agg(orders=Count())',
        f'frame("orders").unique("plan", keep={WINDOW})',
        f'frame("orders").describe({WINDOW})',
        f'frame("orders").lookup("customers", left_on={WINDOW})',
    ],
)
def test_a_column_that_is_not_text_is_refused(source):
    with pytest.raises(
        QueryError, match="allowed: a field name|keep is 'first' or 'last'"
    ) as caught:
        read_code(source)
    assert caught.value.beanie_hint


@pytest.mark.parametrize(
    "source",
    [
        'frame("orders").lookup("customers", left_on="customer", right_on=5)',
        'frame("orders").lookup("customers", left_on="customer", right_on=None)',
        'frame("orders").join("customers", left_on="customer", right_on=5)',
        'frame("orders").lookup("customers", left_on="customer", right_on="id", as_=5)',
        'frame("orders").join("customers", left_on="customer", right_on="id", as_=5)',
        'frame("orders").top("plan", as_=None)',
        'frame("orders").top("plan", as_=5)',
        'frame("orders").explode("items", index=5)',
        'frame("orders").unpivot(["amount"], variable_name=5)',
        'frame("orders").unpivot(["amount"], value_name=6)',
    ],
)
def test_a_name_a_step_makes_or_reads_elsewhere_is_text(source):
    with pytest.raises(QueryError, match="allowed: a field name") as caught:
        read_code(source)
    assert caught.value.beanie_hint
