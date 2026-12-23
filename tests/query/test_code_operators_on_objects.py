"""An operator written in the code on an object that does not support it (a
total plus a number, two totals compared, a minus in front of a rank, a tilde
in front of the code of a collection) is refused with a `CodeError` and a
hint, as the operators on a field already are (docs/batteries/admin-data.md
"Code instead of a pipeline")."""

import pytest

from beanie.exceptions import CodeError
from beanie.platform.explore._code import read_code

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "source",
    [
        'frame("orders").group_by("plan").agg(total=Sum("amount") + 1)',
        'frame("orders").group_by("plan").agg(total=Sum("amount") * 2)',
        'frame("orders").with_columns(both=Sum("amount") - Sum("tax"))',
        'frame("orders").with_columns(both=Sum("amount") / Count())',
        'frame("orders").filter(Sum("amount") < Sum("tax"))',
        'frame("orders").filter(Count() >= 5)',
        'frame("orders").with_columns(both=Sum("amount") & Count())',
        'frame("orders").with_columns(both=Sum("amount") | Count())',
        'frame("orders").with_columns(negated=-Rank())',
        'frame("orders").with_columns(inverted=~Sum("amount"))',
        'frame("orders").with_columns(inverted=~frame("orders"))',
        'frame("orders").with_columns(negated=-col)',
    ],
)
def test_an_operator_on_an_object_that_has_none_is_refused(source):
    with pytest.raises(TypeError) as caught:
        read_code(source)
    if type(caught.value) is TypeError:
        pytest.fail(f"a bare TypeError left the reader: {caught.value}")
    assert isinstance(caught.value, CodeError)
    assert "the call does not fit" in str(caught.value)
    assert "Fields take" in caught.value.beanie_hint


def written(expression):
    return f'frame("orders").with_columns(x={expression})'


@pytest.mark.parametrize(
    "expression",
    [
        '"s" + Sum("amount")',
        'Sum("amount") * "s"',
        '[1] + Sum("amount")',
        'Sum("amount") * [1]',
        '"s" + Count()',
        "Count() * [1]",
        '"s" * Rank()',
        'Rank() * "s"',
        "[1] + Rank()",
        'frame("orders") * [1]',
        '[1] + frame("orders")',
        '"s" + frame("orders")',
        "col + 1",
        "Sum + 1",
        "agg + 1",
        "-agg",
    ],
)
def test_a_text_or_a_list_next_to_an_object_that_has_no_operator_is_refused(
    expression,
):
    with pytest.raises(TypeError) as caught:
        read_code(written(expression))
    if type(caught.value) is TypeError:
        pytest.fail(f"a bare TypeError left the reader: {caught.value}")
    assert isinstance(caught.value, CodeError)
    assert "the call does not fit" in str(caught.value)
    assert caught.value.beanie_hint


@pytest.mark.parametrize(
    ("expression", "stages"),
    [
        ('"s" + col("a")', [{"$set": {"x": {"$add": ["$a", "s"]}}}]),
        ('"s" * col("a")', [{"$set": {"x": {"$multiply": ["$a", "s"]}}}]),
        ('[1] + Col("a")', [{"$set": {"x": {"$add": ["$a", [1]]}}}]),
        ('"s" + Lit(1)', [{"$set": {"x": {"$add": [{"$literal": 1}, "s"]}}}]),
        (
            '"s" + Sum("a").over(partition_by="b")',
            [
                {
                    "$setWindowFields": {
                        "output": {"__window_1": {"$sum": "$a"}},
                        "partitionBy": "$b",
                    }
                },
                {"$set": {"x": {"$add": ["$__window_1", "s"]}}},
                {"$unset": ["__window_1"]},
            ],
        ),
    ],
)
def test_a_text_or_a_list_on_the_left_of_a_field_still_reads(
    expression, stages
):
    assert read_code(written(expression)).pipeline == stages
