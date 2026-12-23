"""The one place that builds the dict of the database from an operator. An
operator of a search is a node; `compile_node(node, command)` gives its dict,
and it is also the one place that knows which command takes which node: an
operator of an update is not a condition of a search."""

from collections.abc import Callable, Mapping
from typing import Any

from beanie._odm.operators import BaseOperator
from beanie._odm.operators.find import BaseFindOperator
from beanie._odm.operators.find.array import All, ElemMatch, Size
from beanie._odm.operators.find.bitwise import BaseFindBitwiseOperator
from beanie._odm.operators.find.comparison import (
    Compare,
    Eq,
    column_operand,
    field_path,
)
from beanie._odm.operators.find.element import Exists, Type
from beanie._odm.operators.find.evaluation import (
    Expr,
    JsonSchema,
    Mod,
    RegEx,
    Text,
)
from beanie._odm.operators.find.geospatial import (
    Box,
    GeoIntersects,
    GeoWithin,
    Near,
)
from beanie._odm.operators.find.logical import (
    And,
    Logical,
    Nor,
    Not,
    Or,
    checked_operands,
)
from beanie._odm.operators.update import BaseUpdateOperator
from beanie.exceptions import QueryError, UsageError

COMMANDS = ("find", "update")


def refuse_in_command(node: Any, command: str) -> None:
    """Raise `QueryError` when `node` is not allowed in `command`.

    :raises QueryError: an operator of an update in a search (also inside the
        parts of `And`, `Or`, `Nor` and `Not`), an operator of a search in an
        update, or a command that is not known
    """
    if command not in COMMANDS:
        raise QueryError(
            f"{command!r} is not a command that compiles an operator",
            hint=f"The commands are {', '.join(COMMANDS)}.",
        )
    if isinstance(node, Logical):
        for part in node.parts:
            refuse_in_command(part, command)
    name = type(node).__name__
    if command == "find" and isinstance(node, BaseUpdateOperator):
        raise QueryError(
            f"{name} is an operator of an update, not a condition of a search",
            hint="Pass it to update(...), for example "
            f"Model.find(...).update({name}(...)); "
            "a search takes conditions such as Model.price > 1.",
        )
    if command == "update" and isinstance(node, Compare):
        raise QueryError(
            f"{name} is a condition of a search, not an operator of an update",
            hint="Pass it to find(...); update(...) takes operators such "
            "as Set(...).",
        )


def _compile_compare(node: Compare) -> dict[str, Any]:
    column = column_operand(node.other)
    # `Eq.operator` stays "" as in 2.2.0; the database name is `$eq`
    operator = "$eq" if isinstance(node, Eq) else node.operator
    if column is not None:
        # Another column, not a value: compare the two inside `$expr`.
        if operator == "$nin":
            # `$nin` is a query operator, not an aggregation one: inside
            # `$expr` the same test is `$not` of `$in`.
            return {
                "$expr": {"$not": [{"$in": [field_path(node.field), column]}]}
            }
        return {"$expr": {operator: [field_path(node.field), column]}}
    key = str(node.field)
    if operator == "$eq":
        return {key: node.other}
    return {key: {operator: node.other}}


def _compiled_parts(parts: Any) -> list[Any]:
    """The operands as the dict holds them. An operand that is an operator
    stays the operator, as in 2.2.0: `And(a, b).query["$and"][0]` is `a`
    (it equals the dict of `a`, and the driver writes it as that dict)."""
    return list(parts)


def _not_of_query(expression: Mapping[str, Any]) -> Mapping[str, Any]:
    """`Not` of the query of one field, or of `$or`, `$and` and `$expr`."""
    if len(expression) != 1:
        raise QueryError(
            "Not() takes the query of one field, such as "
            "Not(Product.price < 10), got "
            f"{len(expression)} keys. To negate several conditions use "
            "Not(And(...)) or Not(Or(...)).",
            hint="Wrap the conditions: Not(And(a, b)) matches when not both hold, Not(Or(a, b)) matches when neither holds.",
        )
    # A field name may be a FieldRef, whose == builds a query
    field = next(iter(expression))
    key = str(field)
    value = expression[field]
    if key == "$or":
        return {"$nor": value}
    if key == "$and":
        return {"$nor": [{"$and": value}]}
    if key == "$expr":
        return {"$expr": {"$not": value}}
    if key.startswith("$"):
        raise QueryError(
            f"Not() can not negate {key}. It supports Or, And and Expr; "
            "for other operators negate the field operator inside, for "
            "example Not(Product.price < 10), or build the query with "
            "Nor(...).",
            hint="Negate the field condition inside, for example Not(Product.price < 10), or use Nor(...).",
        )
    if isinstance(value, Mapping):
        if not value:
            raise QueryError(
                f"Not() got an empty condition for {key!r}; give it "
                "a comparison such as Product.price < 10",
                hint="Give the field a comparison, for example Not(Product.price < 10).",
            )
        if any(not isinstance(name, str) for name in value):
            raise QueryError(
                f"Not() got a condition for {key!r} with a key that is "
                "not text; give it a comparison such as "
                "Product.price < 10",
                hint="Give the field a comparison with text keys, for example Not(Product.price < 10).",
            )
        if next(iter(value)).startswith("$"):
            return {key: {"$not": value}}
    return {key: {"$not": {"$eq": value}}}


def _compile_not(node: Not) -> Mapping[str, Any]:
    expression = node.expression
    if isinstance(expression, Or):
        return {"$nor": _compiled_parts(expression.expressions)}
    if isinstance(expression, And):
        operands = _compiled_parts(expression.expressions)
        if len(operands) == 1:
            return {"$nor": operands}
        return {"$nor": [{"$and": operands}]}
    if isinstance(expression, Nor):
        raise QueryError(
            "Not(Nor(...)) is Or(...); write Or(...) instead.",
            hint="Write Or(...) with the same conditions.",
        )
    if isinstance(expression, BaseOperator):
        expression = compile_node(expression)
    return _not_of_query(expression)


def _compile_logical(node: Logical) -> Mapping[str, Any]:
    if isinstance(node, Not):
        return _compile_not(node)
    name = type(node).__name__
    operands = _compiled_parts(checked_operands(name, list(node.parts)))
    if len(operands) == 1 and not isinstance(node, Nor):
        return operands[0]
    return {node.operator: operands}


def _regex(node: Any) -> dict[str, Any]:
    expression = {"$regex": node.pattern}
    if node.options:
        expression["$options"] = node.options
    return {str(node.field): expression}


def _text(node: Any) -> dict[str, Any]:
    expression: dict[str, Any] = {
        "$search": node.search,
        "$caseSensitive": node.case_sensitive,
    }
    if node.language:
        expression["$language"] = node.language
    if node.diacritic_sensitive is not None:
        expression["$diacriticSensitive"] = node.diacritic_sensitive
    return {"$text": expression}


def _geometry(name: str) -> Callable[[Any], Mapping[str, Any]]:
    """`$geoIntersects` and `$geoWithin` of a shape given as type and
    coordinates."""
    return lambda n: {
        str(n.field): {
            name: {
                "$geometry": {
                    "type": n.geo_type,
                    "coordinates": n.coordinates,
                }
            }
        }
    }


def _near(node: Any) -> dict[str, Any]:
    inner: dict[str, Any] = {
        "$geometry": {
            "type": "Point",
            "coordinates": [node.longitude, node.latitude],
        },
    }
    if node.max_distance is not None:
        inner["$maxDistance"] = node.max_distance
    if node.min_distance is not None:
        inner["$minDistance"] = node.min_distance
    return {str(node.field): {node.operator: inner}}


# The leaf operators of a search: the class and what it compiles to. A
# subclass of one is compiled like it.
_LEAVES: dict[type, Callable[[Any], Mapping[str, Any]]] = {
    All: lambda n: {str(n.field): {"$all": n.values_list}},
    ElemMatch: lambda n: {str(n.field): {"$elemMatch": n.expression}},
    Size: lambda n: {str(n.field): {"$size": n.num}},
    Exists: lambda n: {str(n.field): {"$exists": n.value}},
    Type: lambda n: {str(n.field): {"$type": n.types}},
    Expr: lambda n: {"$expr": n.expression},
    JsonSchema: lambda n: {"$jsonSchema": n.expression},
    Mod: lambda n: {str(n.field): {"$mod": [n.divisor, n.remainder]}},
    RegEx: _regex,
    Text: _text,
    BaseFindBitwiseOperator: lambda n: {str(n.field): {n.operator: n.bitmask}},
    GeoIntersects: _geometry("$geoIntersects"),
    GeoWithin: _geometry("$geoWithin"),
    Box: lambda n: {str(n.field): {"$geoWithin": {"$box": n.coordinates}}},
    Near: _near,
}


def _compile_leaf(node: Any) -> Mapping[str, Any] | None:
    for klass in type(node).__mro__:
        if klass in _LEAVES:
            return _LEAVES[klass](node)
    return None


def compile_node(node: Any, command: str | None = None) -> Any:
    """The dict of the database for an operator, in a command (`"find"` or
    `"update"`; by default the command of the operator's own kind). The
    operators that are not nodes yet give their own dict."""
    if command is None:
        command = "update" if isinstance(node, BaseUpdateOperator) else "find"
    refuse_in_command(node, command)
    if isinstance(node, Compare):
        return _compile_compare(node)
    if isinstance(node, Logical):
        return _compile_logical(node)
    if isinstance(node, BaseFindOperator):
        leaf = _compile_leaf(node)
        if leaf is not None:
            return leaf
    if isinstance(node, BaseOperator):
        if type(node).query is BaseFindOperator.query:
            raise UsageError(
                f"{type(node).__name__} has no compile in compile_node",
                hint="Add the class to beanie/_odm/operators/compile.py.",
            )
        return node.query  # an update operator: not a node yet
    return node
