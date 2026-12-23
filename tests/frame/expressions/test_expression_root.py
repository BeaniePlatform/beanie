"""`beanie.agg` has one root, `Expression`, with `compile()`. The accumulators,
the windows (`Rows`, `Range`), the rankings (`Rank`, `DenseRank`,
`RowNumber`), `Shift`, `ExpMovingAvg`, `WindowExpr` and the expressions
(`AggExpr` results such as `Abs(...)`) all are one. `WindowExpr` does not
inherit a class of a private module (docs/frame/columns.md "Functions")."""

import pytest

from beanie import agg

pytestmark = pytest.mark.unit


def _make():
    return {
        "Sum": agg.Sum("x"),
        "Count": agg.Count(),
        "Median": agg.Median("x"),
        "Rows": agg.Rows(-2, 0),
        "Range": agg.Range(-7, 0, unit="day"),
        "Rank": agg.Rank(),
        "DenseRank": agg.DenseRank(),
        "RowNumber": agg.RowNumber(),
        "Shift": agg.Shift("x"),
        "ExpMovingAvg": agg.ExpMovingAvg("x", alpha=0.3),
        "WindowExpr": agg.Sum("x").over(window="all"),
        "Abs": agg.Abs(agg.Lit(1)),
        "Size": agg.Size("tags"),
    }


def test_expression_is_a_public_name_of_agg():
    assert "Expression" in agg.__all__
    assert agg.Expression.__module__ == "beanie.agg"


@pytest.mark.parametrize("name", sorted(_make()))
def test_every_family_is_an_expression_with_compile(name):
    item = _make()[name]
    assert isinstance(item, agg.Expression)
    assert isinstance(item.compile(), dict)


def test_compile_of_the_new_members_gives_the_operator():
    assert agg.Rank().compile() == {"$rank": {}}
    assert agg.RowNumber().compile() == {"$documentNumber": {}}
    assert agg.Shift("x", by=-1).compile() == {
        "$shift": {"output": "$x", "by": -1}
    }
    assert agg.ExpMovingAvg("x", alpha=0.3).compile() == {
        "$expMovingAvg": {"input": "$x", "alpha": 0.3}
    }
    assert agg.Abs(agg.Lit(1)).compile() == agg.Abs(agg.Lit(1)).expr


def test_over_uses_compile():
    window = agg.Shift("x").over(sort="n")
    assert window.operation == agg.Shift("x").compile()


def test_a_window_expr_does_not_inherit_a_private_class():
    private = [
        base
        for base in agg.WindowExpr.__mro__
        if base.__module__.split(".")[1:2] == ["_odm"]
        and base is not agg.WindowExpr
        and base.__name__ not in {"Expression", "AggExpr", "RefusedOperators"}
    ]
    assert private == []
