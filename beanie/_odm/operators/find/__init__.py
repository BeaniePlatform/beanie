from abc import ABC
from collections.abc import Mapping, Sequence
from typing import Any, TypeGuard

from beanie._odm.operators import BaseOperator
from beanie.exceptions import OperatorValueError, QueryError


def is_exact_int(value: Any) -> bool:
    """True for `int` values other than `bool`."""
    return isinstance(value, int) and not isinstance(value, bool)


def is_number(value: Any) -> bool:
    """True for `int` or `float` values other than `bool`."""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def is_sequence(value: Any) -> TypeGuard[Sequence[Any]]:
    """True for sequences other than `str`, `bytes`, or `bytearray`."""
    return isinstance(value, Sequence) and not isinstance(
        value, (str, bytes, bytearray)
    )


def precedence_error(symbol: str, other: Any) -> QueryError:
    """The one error of a comparison that lacks its parentheses: `symbol`
    (`&` or `|`) joins two comparisons and `other` is not one. Every place
    that meets the mistake (an operator, a field on either side of `&` or
    `|`) raises this one."""
    return QueryError(
        f"{symbol} joins two comparisons, and {other!r} is not one. Put each "
        f"comparison in parentheses: (Product.price > 1) {symbol} "
        "(Product.stock < 5). Without them Python reads "
        f"`a > 1 {symbol} b < 5` as `a > (1 {symbol} b) < 5`.",
        hint="Put each comparison in parentheses: "
        f"(Product.price > 1) {symbol} (Product.stock < 5).",
    )


def _operand(other: Any, symbol: str) -> Any:
    """A comparison, a filter dictionary or a comparison of expressions."""
    from beanie._odm.expressions import AggExpr

    if isinstance(other, BaseFindOperator | Mapping):
        return other
    if isinstance(other, AggExpr):
        return {"$expr": other.expr}
    raise precedence_error(symbol, other)


def refuse_bad_field(operator: str, field: Any) -> None:
    """The field of a query operator is a model field or its name as text:
    the operator uses it as a key of a dict."""
    from beanie._odm.fields.reference import FieldRef

    if not isinstance(field, str | FieldRef):
        raise OperatorValueError(
            f"{operator} needs a field, got {type(field).__name__}",
            hint="Pass a model field, for example Product.price, or the "
            "name of the field as text, for example 'price'.",
        )
    if isinstance(field, str) and field.startswith("$"):
        raise QueryError(
            f"{operator} takes a field name, not an operator ({field!r})",
            hint="Pass a field name without a leading '$'; for raw MongoDB "
            "operators, pass a filter dict to find({...}).",
        )


class BaseFindOperator(BaseOperator, ABC):
    @property
    def query(self) -> Mapping[str, Any]:
        """The MongoDB expression of the operator: the compile of its node."""
        from beanie._odm.operators.compile import compile_node

        return compile_node(self)

    def __and__(self, other: Any) -> Any:
        """`(a) & (b)` is `And(a, b)`; `a & b & c` is one `And(a, b, c)`."""
        from beanie._odm.operators.find.logical import And

        right = _operand(other, "&")
        if isinstance(self, And):
            return And(*self.expressions, right)
        return And(self, right)

    def __rand__(self, other: Any) -> Any:
        """`{...} & (b)`: the same as `(b) & {...}` with the sides kept."""
        from beanie._odm.operators.find.logical import And

        return And(_operand(other, "&"), self)

    def __ror__(self, other: Any) -> Any:
        """`{...} | (b)`: the same as `(b) | {...}` with the sides kept."""
        from beanie._odm.operators.find.logical import Or

        return Or(_operand(other, "|"), self)

    def __or__(self, other: Any) -> Any:
        """`(a) | (b)` is `Or(a, b)`; `a | b | c` is one `Or(a, b, c)`."""
        from beanie._odm.operators.find.logical import Or

        right = _operand(other, "|")
        if isinstance(self, Or):
            return Or(*self.expressions, right)
        return Or(self, right)

    def __invert__(self) -> Any:
        """`~a` is a query that matches what `a` does not match."""
        from beanie._odm.operators.find.logical import Nor

        return Nor(self)
