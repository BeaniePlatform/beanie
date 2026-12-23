"""
Expression functions for `Frame`: text, dates, math, null and type.

Each function is a class in the style of `agg.Size` and `agg.When`: the field
comes first and everything else is an argument. The result is an expression
that works wherever an expression does: `with_columns`, `filter` (as a
comparison), `agg.When`, an accumulator (`agg.Sum(agg.Round(...))`), a group
key (`group_by(year=agg.Year(...))`), and it nests in other expressions and in
arithmetic.

How an argument is read:

- where a function takes a field (the first argument of most of them), a model
  field (`Order.total`), a path as text (`"items.sku"`) or an expression is
  read as a field or as the expression;
- where it takes a value (the pattern of `Contains`, the parts of `Concat`),
  text is a value, and a field is written as a model field, as `agg.Col(name)`
  or as an expression. A text that starts with `$` is still text.

The minimum MongoDB version is named where it is not 4.2 or older.
"""

import re
from collections.abc import Mapping
from typing import Any, TypeAlias

from bson import Code

from beanie._odm.expressions import AggExpr, WindowExpr
from beanie._odm.operators.find.comparison import (
    field_path,
    is_field,
    safe_value,
)
from beanie._odm.pipeline_rules import refuse_javascript
from beanie._pipeline import is_forbidden_javascript_or_internal_operator
from beanie.exceptions import QueryError

# a field is a name, a field of a model (a `float` for a type checker, so
# `Any` here) or an expression
_Field: TypeAlias = str | AggExpr | Any

UNITS = (
    "year",
    "quarter",
    "month",
    "week",
    "day",
    "hour",
    "minute",
    "second",
    "millisecond",
)
CAST_TYPES = (
    "double",
    "string",
    "objectId",
    "bool",
    "date",
    "int",
    "long",
    "decimal",
)
_OPERATOR = re.compile(r"\$[A-Za-z][A-Za-z0-9]*")
_MISSING: Any = object()
_OPERATOR_HINT = (
    "To use an operator build the expression with the agg functions, "
    "for example agg.Size(Product.tags), or agg.Op for another one."
)


def literal_text(value: str) -> Any:
    """A text as a value: a text that starts with `$` is `{"$literal": text}`,
    so the database does not read it as a field."""
    return {"$literal": value} if value.startswith("$") else value


def text_argument(name: str, value: Any) -> Any:
    """A plain text argument (`chars`, `timezone`, `format`): text only, and
    a text that starts with `$` is text, never a field of the document."""
    if not isinstance(value, str):
        raise QueryError(
            f"{name} must be text, got {type(value).__name__}",
            hint=f"Give {name} as a plain string.",
        )
    return literal_text(value)


def whole_argument(name: str, value: Any) -> int:
    """A plain whole number argument (`start`, `length`, `every`, `digits`,
    `index`): an `int`, not a `bool`."""
    if not isinstance(value, int) or isinstance(value, bool):
        raise QueryError(
            f"{name} must be a whole number, got {value!r}",
            hint=f"Give {name} as an int.",
        )
    return value


# ----------------------------------------------------------------- reading


def refuse_dollar_field(value: str) -> None:
    """Refuse a field or column name starting with `$`, which MongoDB would
    interpret as a field reference or system variable (`$$ROOT`, etc.)."""
    if value.startswith("$"):
        stripped = value.lstrip("$")
        hint = (
            f"Write the field without the leading '$': {stripped!r}, "
            "or use agg.Op(...) for a server variable."
            if stripped
            else "Write the field name without a leading '$', or use agg.Op(...) for a server variable."
        )
        raise QueryError(
            f"a field name cannot start with '$', got {value!r}",
            hint=hint,
        )


def field_ref(value: Any) -> Any:
    """An argument that is a field: a path as text becomes `"$path"`."""
    if isinstance(value, WindowExpr):
        return value  # a Frame step puts it in a column
    if isinstance(value, AggExpr):
        return value.expr
    if is_field(value):
        return field_path(value)
    if isinstance(value, Code):
        refuse_javascript("An argument", value)
    if isinstance(value, str):
        if not value:
            raise QueryError(
                "a field name cannot be empty",
                hint="Use the name of a field as text, a model field, or Col('name').",
            )
        refuse_dollar_field(value)
        return f"${value}"
    if isinstance(value, Mapping | list | tuple):
        return safe_value("An argument", value, _OPERATOR_HINT)
    return value


def value_ref(value: Any) -> Any:
    """An argument that is a value: only a field or an expression is a ref."""
    if isinstance(value, WindowExpr):
        return value  # a Frame step puts it in a column
    if isinstance(value, AggExpr):
        return value.expr
    if is_field(value):
        return field_path(value)
    if isinstance(value, Code):
        refuse_javascript("A value", value)
    if isinstance(value, str):
        return literal_text(value)
    if isinstance(value, list | tuple):
        return [value_ref(item) for item in value]
    if isinstance(value, Mapping):
        return safe_value(
            "A value",
            value,
            _OPERATOR_HINT,
        )
    return value


def _op_argument(value: Any) -> Any:
    """
    An argument of `Op`, the door to the raw expression: a dict is read as
    written (its operators and `"$name"` texts are MongoDB's), except that an
    operator that runs JavaScript is refused at any depth.
    """
    if isinstance(value, Mapping):
        refuse_javascript("Op", value)
        return _inside(value)
    return value_ref(value)


def _inside(value: Any) -> Any:
    """
    A part of a dict argument (`Op("$regexFind", {"input": Col("name")})`): a
    field, `Col` or an expression becomes its reference, a dict or a list is
    read the same way, and text stays as written, so `"$name"` and `"$$value"`
    are the ones of MongoDB. That is the door of `Op`. Operators that run
    JavaScript are refused at any depth.
    """
    if isinstance(value, WindowExpr):
        return value
    if isinstance(value, AggExpr):
        return value.expr
    if is_field(value):
        return field_path(value)
    if isinstance(value, Mapping):
        refuse_javascript("A value", value)
        return {key: _inside(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_inside(item) for item in value]
    return value


def _unit(unit: Any) -> str:
    if unit not in UNITS:
        raise QueryError(
            f"unit must be one of {', '.join(UNITS)}, got {unit!r}",
            hint=f"Use one of: {', '.join(UNITS)}.",
        )
    return str(unit)


def _count(values: tuple[Any, ...], name: str) -> None:
    if len(values) < 2:
        raise QueryError(
            f"{name} needs at least two values",
            hint=f"Give {name} two or more values.",
        )


# -------------------------------------------------------------------- base


class _Unary(AggExpr):
    operator = ""

    def __init__(self, field: _Field) -> None:
        super().__init__({self.operator: field_ref(field)})


class _DatePart(AggExpr):
    operator = ""

    def __init__(self, field: _Field, timezone: str | None = None) -> None:
        date = field_ref(field)
        super().__init__(
            {self.operator: date}
            if timezone is None
            else {
                self.operator: {
                    "date": date,
                    "timezone": text_argument("timezone", timezone),
                }
            }
        )


# -------------------------------------------------------------------- text


class Upper(_Unary):
    """`$toUpper`. A null becomes an empty text."""

    operator = "$toUpper"


class Lower(_Unary):
    """`$toLower`. A null becomes an empty text."""

    operator = "$toLower"


class Length(_Unary):
    """`$strLenCP` - the number of characters (code points) of a text."""

    operator = "$strLenCP"


class Concat(AggExpr):
    """
    `$concat` - the parts joined into one text. A part is text, a model field
    or an expression. A null part makes the result null.
    """

    def __init__(self, *parts: Any) -> None:
        if not parts:
            raise QueryError(
                "Concat needs at least one part",
                hint="Give at least one part: a text, a model field or an expression.",
            )
        for part in parts:
            if isinstance(part, Mapping | list | tuple):
                raise QueryError(
                    "a part of Concat is a text, a model field or an "
                    f"expression, got {type(part).__name__}",
                    hint="Give each part as its own argument: Concat('a', 'b'); join a list first.",
                )
        super().__init__({"$concat": [value_ref(part) for part in parts]})


class Slice(AggExpr):
    """`$substrCP` - `length` characters from `start` (0 is the first)."""

    def __init__(self, field: _Field, start: int, length: int | None = None):
        text = field_ref(field)
        size = (
            {"$strLenCP": text}
            if length is None
            else whole_argument("length", length)
        )
        super().__init__(
            {"$substrCP": [text, whole_argument("start", start), size]}
        )


class Strip(AggExpr):
    """`$trim` - the text without white space (or the given `chars`) at both ends."""

    def __init__(self, field: _Field, chars: str | None = None) -> None:
        spec: dict[str, Any] = {"input": field_ref(field)}
        if chars is not None:
            spec["chars"] = text_argument("chars", chars)
        super().__init__({"$trim": spec})


class ReplaceAll(AggExpr):
    """
    `$replaceAll` - every `old` in the text replaced by `new`; with
    `first=True` only the first one (`$replaceOne`). MongoDB 4.4.

    The name repeats the MongoDB operator `$replaceAll`. `Replace` is not
    used: it is the event of a hook in `beanie.actions`.
    """

    def __init__(
        self, field: _Field, old: str, new: str, *, first: bool = False
    ) -> None:
        super().__init__(
            {
                "$replaceOne" if first else "$replaceAll": {
                    "input": field_ref(field),
                    "find": value_ref(old),
                    "replacement": value_ref(new),
                }
            }
        )


class Split(AggExpr):
    """`$split` - the text cut at every `sep`, as a list."""

    def __init__(self, field: _Field, sep: str) -> None:
        super().__init__({"$split": [field_ref(field), value_ref(sep)]})


def _text(name: str, value: Any) -> str:
    """`value` when it is text, else a `QueryError` that says what is
    wanted (a number or None would end in a bare TypeError)."""
    if not isinstance(value, str):
        raise QueryError(
            f"{name} must be text, got {type(value).__name__} ({value!r}). "
            f'Example: {name}="abc".',
            hint=f'Pass text for {name}, for example {name}="abc".',
        )
    return value


class Contains(AggExpr):
    """
    Whether the text holds `pattern` - `$regexMatch`. The pattern is plain
    text unless `literal=False`, then it is a regular expression (PCRE).
    """

    def __init__(
        self,
        field: _Field,
        pattern: str,
        *,
        literal: bool = True,
        ignore_case: bool = False,
    ) -> None:
        text = _text("pattern", pattern)
        spec: dict[str, Any] = {
            "input": field_ref(field),
            "regex": re.escape(text) if literal else text,
        }
        if ignore_case:
            spec["options"] = "i"
        super().__init__({"$regexMatch": spec})


class StartsWith(AggExpr):
    """Whether the text starts with `prefix` (plain text) - `$regexMatch`."""

    def __init__(self, field: _Field, prefix: str) -> None:
        super().__init__(
            {
                "$regexMatch": {
                    "input": field_ref(field),
                    "regex": "^" + re.escape(_text("prefix", prefix)),
                }
            }
        )


class EndsWith(AggExpr):
    """Whether the text ends with `suffix` (plain text) - `$regexMatch`."""

    def __init__(self, field: _Field, suffix: str) -> None:
        super().__init__(
            {
                "$regexMatch": {
                    "input": field_ref(field),
                    "regex": re.escape(_text("suffix", suffix)) + "$",
                }
            }
        )


# ------------------------------------------------------------------- dates


class Year(_DatePart):
    """`$year`. Give `timezone` ("Europe/Berlin") to read it in that zone."""

    operator = "$year"


class Month(_DatePart):
    """`$month`, 1 to 12."""

    operator = "$month"


class Day(_DatePart):
    """`$dayOfMonth`, 1 to 31."""

    operator = "$dayOfMonth"


class Hour(_DatePart):
    """`$hour`, 0 to 23."""

    operator = "$hour"


class Minute(_DatePart):
    """`$minute`, 0 to 59."""

    operator = "$minute"


class Second(_DatePart):
    """`$second`, 0 to 59."""

    operator = "$second"


class Weekday(_DatePart):
    """`$isoDayOfWeek` - Monday is 1 and Sunday is 7, as in Polars."""

    operator = "$isoDayOfWeek"


class DateDiff(AggExpr):
    """
    `$dateDiff` - the number of `unit` boundaries between two dates (MongoDB
    5.0). `start` and `end` are fields, expressions or date values.
    """

    def __init__(
        self,
        start: Any,
        end: Any,
        unit: str,
        timezone: str | None = None,
    ) -> None:
        spec: dict[str, Any] = {
            "startDate": field_ref(start),
            "endDate": field_ref(end),
            "unit": _unit(unit),
        }
        if timezone is not None:
            spec["timezone"] = text_argument("timezone", timezone)
        super().__init__({"$dateDiff": spec})


class DateAdd(AggExpr):
    """`$dateAdd` - a date moved by `amount` of `unit` (MongoDB 5.0)."""

    def __init__(
        self,
        field: _Field,
        amount: Any,
        unit: str,
        timezone: str | None = None,
    ) -> None:
        spec: dict[str, Any] = {
            "startDate": field_ref(field),
            "unit": _unit(unit),
            "amount": value_ref(amount),
        }
        if timezone is not None:
            spec["timezone"] = text_argument("timezone", timezone)
        super().__init__({"$dateAdd": spec})


class DateTrunc(AggExpr):
    """
    `$dateTrunc` - a date cut down to the start of its `unit`, in bins of
    `every` units when given (MongoDB 5.0).
    """

    def __init__(
        self,
        field: _Field,
        unit: str,
        every: int | None = None,
        timezone: str | None = None,
    ) -> None:
        spec: dict[str, Any] = {"date": field_ref(field), "unit": _unit(unit)}
        if every is not None:
            spec["binSize"] = whole_argument("every", every)
        if timezone is not None:
            spec["timezone"] = text_argument("timezone", timezone)
        super().__init__({"$dateTrunc": spec})


class FormatDate(AggExpr):
    """`$dateToString` - a date as text, by default `2025-01-31`."""

    def __init__(
        self,
        field: _Field,
        format: str = "%Y-%m-%d",
        timezone: str | None = None,
    ) -> None:
        spec: dict[str, Any] = {
            "date": field_ref(field),
            "format": text_argument("format", format),
        }
        if timezone is not None:
            spec["timezone"] = text_argument("timezone", timezone)
        super().__init__({"$dateToString": spec})


class ParseDate(AggExpr):
    """
    `$dateFromString` - a text read as a date. `on_error` and `on_null` are
    the values for a text that cannot be read and for a null.
    """

    def __init__(
        self,
        field: _Field,
        format: str | None = None,
        timezone: str | None = None,
        on_error: Any = _MISSING,
        on_null: Any = _MISSING,
    ) -> None:
        spec: dict[str, Any] = {"dateString": field_ref(field)}
        if format is not None:
            spec["format"] = text_argument("format", format)
        if timezone is not None:
            spec["timezone"] = text_argument("timezone", timezone)
        if on_error is not _MISSING:
            spec["onError"] = value_ref(on_error)
        if on_null is not _MISSING:
            spec["onNull"] = value_ref(on_null)
        super().__init__({"$dateFromString": spec})


# -------------------------------------------------------------------- math


class Round(AggExpr):
    """`$round` - to `digits` places after the point (a negative number rounds the tens)."""

    def __init__(self, field: _Field, digits: int = 0) -> None:
        super().__init__(
            {"$round": [field_ref(field), whole_argument("digits", digits)]}
        )


class Abs(_Unary):
    """`$abs`."""

    operator = "$abs"


class Ceil(_Unary):
    """`$ceil`."""

    operator = "$ceil"


class Floor(_Unary):
    """`$floor`."""

    operator = "$floor"


class Sqrt(_Unary):
    """`$sqrt`."""

    operator = "$sqrt"


def _refuse_str_argument(op_name: str, arg_name: str, value: Any) -> None:
    if isinstance(value, str):
        raise QueryError(
            f"{arg_name} of {op_name} cannot be a str ({value!r})",
            hint=f"Pass a number, a model field, or Col({value!r}) for a field; use Lit({value!r}) for a literal.",
        )


class Pow(AggExpr):
    """`$pow` - `base` to the power of `exponent`."""

    def __init__(self, base: Any, exponent: Any) -> None:
        _refuse_str_argument("Pow", "exponent", exponent)
        super().__init__({"$pow": [field_ref(base), value_ref(exponent)]})


class Mod(AggExpr):
    """`$mod` - the remainder of a division."""

    def __init__(self, field: _Field, divisor: Any) -> None:
        _refuse_str_argument("Mod", "divisor", divisor)
        super().__init__({"$mod": [field_ref(field), value_ref(divisor)]})


class Least(AggExpr):
    """The smallest of the values of one row (`$min` of a list). Every
    argument is read as a field reference (`field_ref`); pass `Lit(...)` for a
    literal string."""

    def __init__(self, first: Any, *others: Any) -> None:
        _count((first, *others), "Least")
        super().__init__(
            {"$min": [field_ref(item) for item in (first, *others)]}
        )


class Greatest(AggExpr):
    """The greatest of the values of one row (`$max` of a list). Every
    argument is read as a field reference (`field_ref`); pass `Lit(...)` for a
    literal string."""

    def __init__(self, first: Any, *others: Any) -> None:
        _count((first, *others), "Greatest")
        super().__init__(
            {"$max": [field_ref(item) for item in (first, *others)]}
        )


class Clip(AggExpr):
    """A number held between `low` and `high` (give one or both)."""

    def __init__(
        self, field: _Field, low: Any = _MISSING, high: Any = _MISSING
    ) -> None:
        if low is _MISSING and high is _MISSING:
            raise QueryError(
                "Clip needs low or high",
                hint="Give low, high or both, for example Clip(Order.price, low=0, high=100).",
            )
        expression = field_ref(field)
        if low is not _MISSING:
            expression = {"$max": [expression, value_ref(low)]}
        if high is not _MISSING:
            expression = {"$min": [expression, value_ref(high)]}
        super().__init__(expression)


# ------------------------------------------------------------- null, type


class Coalesce(AggExpr):
    """
    The first value that is not null or missing. The first argument is a
    field, the others are values or fields (`Coalesce(Order.coupon, "none")`).
    """

    def __init__(self, first: Any, *others: Any) -> None:
        _count((first, *others), "Coalesce")
        values = [value_ref(o) for o in others]
        expression = values[-1]
        for value in reversed(values[:-1]):
            expression = {"$ifNull": [value, expression]}
        super().__init__({"$ifNull": [field_ref(first), expression]})


class IsNull(AggExpr):
    """True when the field is null or missing."""

    def __init__(self, field: _Field) -> None:
        super().__init__({"$lte": [field_ref(field), None]})


class NotNull(AggExpr):
    """True when the field has a value."""

    def __init__(self, field: _Field) -> None:
        super().__init__({"$gt": [field_ref(field), None]})


class Type(_Unary):
    """`$type` - the BSON type name of a value: `"double"`, `"string"`,
    `"int"`, `"null"`, `"array"` and so on; `"missing"` for a field the row
    does not have."""

    operator = "$type"


class Cast(AggExpr):
    """
    `$convert` - a value as another type: `double`, `string`, `objectId`,
    `bool`, `date`, `int`, `long` or `decimal`. Without `on_error` a value that
    cannot be converted fails the query; `on_error` and `on_null` give the
    value to use instead.
    """

    def __init__(
        self,
        field: _Field,
        to: str,
        on_error: Any = _MISSING,
        on_null: Any = _MISSING,
    ) -> None:
        if to not in CAST_TYPES:
            raise QueryError(
                f"type must be one of {', '.join(CAST_TYPES)}, got {to!r}",
                hint=f"Use one of: {', '.join(CAST_TYPES)}.",
            )
        spec: dict[str, Any] = {"input": field_ref(field), "to": to}
        if on_error is not _MISSING:
            spec["onError"] = value_ref(on_error)
        if on_null is not _MISSING:
            spec["onNull"] = value_ref(on_null)
        super().__init__({"$convert": spec})


class At(AggExpr):
    """`$arrayElemAt` - the element of a list at `index` (negative counts from the end)."""

    def __init__(self, field: _Field, index: int) -> None:
        super().__init__(
            {
                "$arrayElemAt": [
                    field_ref(field),
                    whole_argument("index", index),
                ]
            }
        )


# --------------------------------------------------- literals and the rest


class Lit(AggExpr):
    """`$literal` - a value that is never read as a field or an operator."""

    def __init__(self, value: Any) -> None:
        super().__init__({"$literal": value})


class Col(AggExpr):
    """A column by its name, such as one made by `group_by().agg()`. A
    system variable such as `$$ROOT` is not a column and is refused."""

    def __init__(self, name: str) -> None:
        if isinstance(name, str) and name.startswith("$$"):
            raise QueryError(
                f"Col takes the name of a column, got the variable {name!r}",
                hint="Give the name of a column; for a whole row or another variable use Op with the variable written out.",
            )
        super().__init__(field_ref(name))


class Op(AggExpr):
    """
    Any other MongoDB expression operator: `Op("$toLong", Order.price)`. The
    arguments are values (text is text; a field is a model field, `Col(...)`
    or an expression). The operators that run JavaScript are refused.
    """

    def __init__(self, operator: str, *args: Any) -> None:
        if not isinstance(operator, str) or not _OPERATOR.fullmatch(operator):
            raise QueryError(
                f"an operator is written like '$toUpper', got {operator!r}",
                hint="Write the operator with a dollar sign and a name, for example Op('$toUpper', Order.name).",
            )
        if is_forbidden_javascript_or_internal_operator(operator):
            raise QueryError(
                f"{operator} runs JavaScript on the server and is not allowed",
                hint="Use another operator; the operators that run JavaScript are refused.",
            )
        if operator == "$literal":
            if len(args) != 1:
                raise QueryError(
                    f"$literal takes exactly one value, got {len(args)}",
                    hint="Write Op('$literal', value) with one value; the text is kept as written, also a text that starts with '$'.",
                )
            super().__init__({operator: args[0]})
            return
        values = [_op_argument(arg) for arg in args]
        operand: Any
        if not values:
            operand = {}
        elif len(values) == 1 and not isinstance(values[0], list):
            operand = values[0]
        else:
            operand = values
        super().__init__({operator: operand})
