import pytest

from beanie._odm.expressions import AggExpr
from beanie._odm.fields import raw_ref

pytestmark = pytest.mark.unit


def test_field_ref_arithmetic_builds_agg_expressions() -> None:
    quantity = raw_ref("quantity")
    cases = [
        (quantity * 2, {"$multiply": ["$quantity", 2]}),
        (2 * quantity, {"$multiply": ["$quantity", 2]}),
        (quantity + 1, {"$add": ["$quantity", 1]}),
        (1 + quantity, {"$add": ["$quantity", 1]}),
        (quantity - 1, {"$subtract": ["$quantity", 1]}),
        (1 - quantity, {"$subtract": [1, "$quantity"]}),
        (quantity / 2, {"$divide": ["$quantity", 2]}),
        (2 / quantity, {"$divide": [2, "$quantity"]}),
        (quantity * 2 + 1, {"$add": [{"$multiply": ["$quantity", 2]}, 1]}),
    ]

    for expression, expected in cases:
        assert isinstance(expression, AggExpr)
        assert expression.compile() == expected
