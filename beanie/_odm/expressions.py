"""
Compiled MongoDB aggregation expressions, built up through arithmetic on
`FieldRef` (e.g. `Product.price * 0.9`) for use in
`Frame.with_columns(...)`. See docs/frame/columns.md.
"""

from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping
from typing import Any

from beanie._odm.operators import BaseOperator
from beanie._odm.operators.find.comparison import (
    field_path,
    is_field,
    safe_value,
)
from beanie.exceptions import QueryError


def refuse_operator(symbol: str, function: str, example: str) -> QueryError:
    """The error of an operator that a field or an expression has no
    meaning for: it names the agg function that does the job."""
    return QueryError(
        f"a field or an expression has no operator {symbol!r}",
        hint=f"Use {function}: {example}.",
    )


_OPERATORS: dict[str, tuple[str, str, str]] = {
    "mod": ("%", "agg.Mod", "agg.Mod(Order.n, 2)"),
    "floordiv": ("//", "agg.Floor", "agg.Floor(Order.n / 2)"),
    "pow": ("**", "agg.Pow", "agg.Pow(Order.n, 2)"),
}


def _refuse(symbol: str) -> Callable[..., Any]:
    """The method of an operator that the class has no meaning for."""

    def refused(self: Any, *other: Any) -> Any:
        raise QueryError(
            f"{type(self).__name__} has no operator {symbol!r}",
            hint="Operators are for fields and expressions, for example "
            "Order.price * 2; build the value with an agg function first.",
        )

    return refused


class RefusedOperators:
    """
    Every operator, on both sides, is refused with a QueryError (and a hint)
    unless the class defines it: a field, an expression, an accumulator, a
    window or a Frame that is given a plain value or another kind of object
    raises it, and Python's own `TypeError` never leaves an operator. `%`, `//`
    and `**` name the agg function that does the job. `==`, `!=` and the hash
    are not touched. A class that supports an operator defines it itself.
    """

    __slots__ = ()

    def __mod__(self, other: Any) -> Any:
        raise refuse_operator(*_OPERATORS["mod"])

    __rmod__ = __mod__

    def __floordiv__(self, other: Any) -> Any:
        raise refuse_operator(*_OPERATORS["floordiv"])

    __rfloordiv__ = __floordiv__

    def __pow__(self, other: Any, modulo: Any = None) -> Any:
        raise refuse_operator(*_OPERATORS["pow"])

    def __rpow__(self, other: Any, modulo: Any = None) -> Any:
        raise refuse_operator(*_OPERATORS["pow"])

    __add__ = __radd__ = _refuse("+")
    __sub__ = __rsub__ = _refuse("-")
    __mul__ = __rmul__ = _refuse("*")
    __truediv__ = __rtruediv__ = _refuse("/")
    __matmul__ = __rmatmul__ = _refuse("@")
    __lshift__ = __rlshift__ = _refuse("<<")
    __rshift__ = __rrshift__ = _refuse(">>")
    __and__ = __rand__ = _refuse("&")
    __or__ = __ror__ = _refuse("|")
    __xor__ = __rxor__ = _refuse("^")
    __lt__ = _refuse("<")
    __le__ = _refuse("<=")
    __gt__ = _refuse(">")
    __ge__ = _refuse(">=")
    __neg__ = _refuse("-")
    __pos__ = _refuse("+")
    __invert__ = _refuse("~")


class Expression(RefusedOperators, ABC):
    """
    The root of everything in `beanie.agg` that becomes a part of a MongoDB
    aggregation: the expressions, the accumulators, the windows and the
    window functions. `compile()` is the document the database reads.
    """

    __slots__ = ()

    @abstractmethod
    def compile(self) -> dict[str, Any]:
        """The MongoDB form of this object."""

    def __bool__(self) -> bool:
        raise QueryError(
            f"{type(self).__name__} is an expression and has no truth value",
            hint="Pass the expression to .filter(...), .with_columns(...), or "
            "agg.When(...) instead of evaluating it as a bool.",
        )


class AggExpr(Expression):
    """
    Wraps a compiled `$expr`-style MongoDB aggregation expression
    (e.g. `{"$multiply": ["$price", 0.9]}`).
    """

    __slots__ = ("expr",)

    def __init__(self, expr: Any) -> None:
        self.expr = expr

    def compile(self) -> dict[str, Any]:
        return self.expr

    @staticmethod
    def _operand(other: Any) -> Any:
        """
        The operand as the database reads it: an expression as its compiled
        form, a field object as a reference to the field (`"$field"`), and
        anything else as the value it is, checked at any depth (`safe_value`):
        a text that starts with `$` goes in `$literal` (as `agg.Concat` and
        `agg.Lit` do), a dict with a `$` key and code that runs on the server
        are refused.
        """
        if isinstance(other, AggExpr):
            return other.expr
        if is_field(other):
            return field_path(other)
        return safe_value(
            "An expression",
            other,
            "To use an operator in an expression build it with the agg "
            "functions, for example agg.Size(Product.tags).",
        )

    def __mul__(self, other: Any) -> "AggExpr":
        return AggExpr({"$multiply": [self.expr, self._operand(other)]})

    __rmul__ = __mul__

    def __add__(self, other: Any) -> "AggExpr":
        return AggExpr({"$add": [self.expr, self._operand(other)]})

    __radd__ = __add__

    def __sub__(self, other: Any) -> "AggExpr":
        return AggExpr({"$subtract": [self.expr, self._operand(other)]})

    def __rsub__(self, other: Any) -> "AggExpr":
        return AggExpr({"$subtract": [self._operand(other), self.expr]})

    def __truediv__(self, other: Any) -> "AggExpr":
        return AggExpr({"$divide": [self.expr, self._operand(other)]})

    def __rtruediv__(self, other: Any) -> "AggExpr":
        return AggExpr({"$divide": [self._operand(other), self.expr]})

    def __neg__(self) -> Any:
        raise QueryError(
            "an expression has no unary minus",
            hint="Subtract it from zero: 0 - (Order.n * 2).",
        )

    def _compare(self, operator: str, other: Any) -> "AggExpr":
        return AggExpr({operator: [self.expr, self._operand(other)]})

    def __gt__(self, other: Any) -> "AggExpr":
        return self._compare("$gt", other)

    def __ge__(self, other: Any) -> "AggExpr":
        return self._compare("$gte", other)

    def __lt__(self, other: Any) -> "AggExpr":
        return self._compare("$lt", other)

    def __le__(self, other: Any) -> "AggExpr":
        return self._compare("$lte", other)

    def __eq__(self, other: Any) -> Any:
        return self._compare("$eq", other)

    def __ne__(self, other: Any) -> Any:
        return self._compare("$ne", other)


_COMPARISONS = ("$eq", "$ne", "$gt", "$gte", "$lt", "$lte", "$in", "$nin")


def _operator_field(operator: Any) -> Any:
    """The field object an operator was built with, if it targets one field
    (also inside `Not(...)`). Kept across `compile_node`, which stringifies
    dict keys, so `field_path` preserves the owning model."""
    if hasattr(operator, "field"):
        return operator.field
    inner = getattr(operator, "expression", None)
    if inner is not None:
        return _operator_field(inner)
    return None


def condition_expr(condition: Any) -> Any:
    """
    A condition as an aggregation expression.

    The condition is an `AggExpr` (a comparison of expressions) or a filter
    written like the one of `find()`: `{"tier": "gold"}`, `{"n": {"$gt": 1}}`,
    `$and` and `$or`. The operators are those of the filter language.
    """
    if isinstance(condition, AggExpr):
        return condition.expr
    source_field: Any = None
    while isinstance(condition, BaseOperator):  # such as `Product.n > 1`
        from beanie._odm.operators.compile import compile_node

        source_field = _operator_field(condition)
        condition = compile_node(condition)
    if not isinstance(condition, Mapping) or not condition:
        raise QueryError(
            "a condition is a comparison or a non-empty filter",
            hint="Pass a comparison such as Order.price > 5, or a filter dict with at least one key.",
        )
    if set(condition) == {"$expr"}:  # a comparison of two columns
        return condition["$expr"]
    parts: list[Any] = []
    for name, value in condition.items():
        key = str(name)  # a field object compares to text with an operator
        if key in ("$and", "$or"):
            parts.append({key: [condition_expr(item) for item in value]})
        elif key.startswith("$"):
            raise QueryError(
                f"the operator {key} cannot be used in a condition",
                hint="Use a comparison of a field, or $and / $or around comparisons.",
            )
        else:
            field_ref = (
                source_field
                if source_field is not None and key == str(source_field)
                else name
            )
            parts.extend(_field_condition(field_path(field_ref), value))
    return parts[0] if len(parts) == 1 else {"$and": parts}


_WHEN_VALUE_HINT = "Pass a plain value, or use agg.Col('field') to compare with another field."


def _field_condition(field: str, value: Any) -> list[Any]:
    if not (
        isinstance(value, Mapping)
        and value
        and all(str(k).startswith("$") for k in value)
    ):
        return [
            {
                "$eq": [
                    field,
                    safe_value("A condition value", value, _WHEN_VALUE_HINT),
                ]
            }
        ]
    if "$options" in value and "$regex" not in value:
        raise QueryError(
            "$options needs $regex in the same condition, for example "
            "{'$regex': '^a', '$options': 'i'}",
            hint="Add $regex next to $options, for example {'$regex': '^a', '$options': 'i'}.",
        )
    parts: list[Any] = []
    for operator, operand in value.items():
        if operator in _COMPARISONS:
            safe_operand = safe_value(
                "A condition value", operand, _WHEN_VALUE_HINT
            )
            if operator == "$nin":
                parts.append({"$not": [{"$in": [field, safe_operand]}]})
            else:
                parts.append({operator: [field, safe_operand]})
        elif operator == "$exists":
            kind = {"$type": field}
            parts.append({"$ne" if operand else "$eq": [kind, "missing"]})
        elif operator == "$regex":
            regex: dict[str, Any] = {
                "input": field,
                "regex": safe_value(
                    "A regex pattern", operand, _WHEN_VALUE_HINT
                ),
            }
            if "$options" in value:
                regex["options"] = safe_value(
                    "Regex options", value["$options"], _WHEN_VALUE_HINT
                )
            parts.append({"$regexMatch": regex})
        elif operator == "$options":
            continue
        elif operator == "$not" and isinstance(operand, Mapping):
            inner = _field_condition(field, operand)
            parts.append(
                {"$not": [inner[0] if len(inner) == 1 else {"$and": inner}]}
            )
        else:
            raise QueryError(
                f"the operator {operator} cannot be used in a condition",
                hint="Use one of $eq, $ne, $gt, $gte, $lt, $lte, $in, $nin, $exists, $regex or $not on the field; put $and and $or at the top of the filter.",
            )
    return parts


def window_made_from(window: "WindowExpr", reads: Any) -> "WindowExpr":
    """Keep on a window what it was made from (the accumulator, the
    partition and sort arguments as given), so a Frame can tell whose fields
    it reads."""
    window._reads = reads
    return window


def window_reads(window: "WindowExpr") -> Any:
    """What `window_made_from` kept."""
    return window._reads


class WindowExpr(Expression):
    """
    A value computed over a window of rows, made by `.over(...)` of an
    accumulator or a ranking. It goes into `Frame.with_columns(...)` and adds a
    column without removing rows (`$setWindowFields`).
    """

    __slots__ = ("_reads", "operation", "partition_by", "sort")

    def __init__(
        self,
        operation: dict[str, Any],
        partition_by: tuple[str | tuple[str, Any], ...],
        sort: dict[str, int] | None,
    ) -> None:
        self.operation = operation
        self.partition_by = partition_by
        self.sort = sort
        self._reads: Any = ()

    def compile(self) -> dict[str, Any]:
        return self.operation

    @property
    def group(self) -> str:
        """Columns of one `$setWindowFields` stage share this."""
        sort = tuple(self.sort.items()) if self.sort else None
        return repr((self.partition_by, sort))

    # A window value is a part of an expression like a `Col` is: the
    # operators make an `AggExpr` that holds it, and a Frame step puts it in
    # a temporary column.

    def __add__(self, other: Any) -> AggExpr:
        return AggExpr(self) + other

    def __radd__(self, other: Any) -> AggExpr:
        return AggExpr(self).__radd__(other)

    def __sub__(self, other: Any) -> AggExpr:
        return AggExpr(self) - other

    def __rsub__(self, other: Any) -> AggExpr:
        return AggExpr(self).__rsub__(other)

    def __mul__(self, other: Any) -> AggExpr:
        return AggExpr(self) * other

    def __rmul__(self, other: Any) -> AggExpr:
        return AggExpr(self).__rmul__(other)

    def __truediv__(self, other: Any) -> AggExpr:
        return AggExpr(self) / other

    def __rtruediv__(self, other: Any) -> AggExpr:
        return AggExpr(self).__rtruediv__(other)

    def __gt__(self, other: Any) -> AggExpr:
        return AggExpr(self) > other

    def __ge__(self, other: Any) -> AggExpr:
        return AggExpr(self) >= other

    def __lt__(self, other: Any) -> AggExpr:
        return AggExpr(self) < other

    def __le__(self, other: Any) -> AggExpr:
        return AggExpr(self) <= other

    def __eq__(self, other: Any) -> Any:
        return AggExpr(self) == other

    def __ne__(self, other: Any) -> Any:
        return AggExpr(self) != other

    __hash__ = object.__hash__
