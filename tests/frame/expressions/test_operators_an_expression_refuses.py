"""An expression has no `%`, `//`, `**` and no unary minus: each is refused
when it is written, with the agg function that does the job (docs/frame/
errors.md "Your own operators")."""

import pytest

from beanie import agg
from beanie.exceptions import QueryError

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "operation,symbol,function,example",
    [
        (lambda e: e % 2, "%", "agg.Mod", "agg.Mod(Order.n, 2)"),
        (lambda e: 2 % e, "%", "agg.Mod", "agg.Mod(Order.n, 2)"),
        (lambda e: e // 2, "//", "agg.Floor", "agg.Floor(Order.n / 2)"),
        (lambda e: 2 // e, "//", "agg.Floor", "agg.Floor(Order.n / 2)"),
        (lambda e: e**2, "**", "agg.Pow", "agg.Pow(Order.n, 2)"),
        (lambda e: 2**e, "**", "agg.Pow", "agg.Pow(Order.n, 2)"),
    ],
    ids=[
        "mod",
        "mod on the right",
        "floor",
        "floor on the right",
        "pow",
        "pow on the right",
    ],
)
def test_an_operator_an_expression_has_no_meaning_for_names_the_function(
    operation, symbol, function, example
):
    with pytest.raises(QueryError) as caught:
        operation(agg.Abs("total"))
    assert str(caught.value) == (
        f"a field or an expression has no operator {symbol!r}"
    )
    assert caught.value.beanie_hint == f"Use {function}: {example}."


def test_a_minus_before_an_expression_is_refused():
    with pytest.raises(QueryError) as caught:
        -agg.Abs("total")
    assert str(caught.value) == "an expression has no unary minus"
    assert caught.value.beanie_hint == (
        "Subtract it from zero: 0 - (Order.n * 2)."
    )
