"""
Group accumulator expressions for `Frame.group_by(...).agg(...)`.

Kept as a separate namespace (rather than living in `beanie.operators`)
because `beanie.operators` already exports update operators named `Min`
and `Max` (the `$min`/`$max` field-update operators) - a `$group`
accumulator of the same name would collide on `from beanie.operators
import *`. See docs/frame/reference.md.
"""

from typing import Any, Literal, TypeAlias

from beanie._moved import publish
from beanie._numbers import number_of
from beanie._odm.expressions import (
    AggExpr,
    Expression,
    WindowExpr,
    condition_expr,
    window_made_from,
)
from beanie._odm.fields import FieldRef
from beanie._odm.functions import (
    UNITS,
    Abs,
    At,
    Cast,
    Ceil,
    Clip,
    Coalesce,
    Col,
    Concat,
    Contains,
    DateAdd,
    DateDiff,
    DateTrunc,
    Day,
    EndsWith,
    Floor,
    FormatDate,
    Greatest,
    Hour,
    IsNull,
    Least,
    Length,
    Lit,
    Lower,
    Minute,
    Mod,
    Month,
    NotNull,
    Op,
    ParseDate,
    Pow,
    ReplaceAll,
    Round,
    Second,
    Slice,
    Split,
    Sqrt,
    StartsWith,
    Strip,
    Type,
    Upper,
    Weekday,
    Year,
)
from beanie._odm.operators.find.comparison import field_path
from beanie.exceptions import QueryError

__all__ = [
    "Abs",
    "Accumulator",
    "AddToSet",
    "AggExpr",
    "ArraySum",
    "At",
    "Avg",
    "Cast",
    "Ceil",
    "Clip",
    "Coalesce",
    "Col",
    "Concat",
    "Contains",
    "Corr",
    "Count",
    "CountDistinct",
    "Cov",
    "CovPop",
    "DateAdd",
    "DateDiff",
    "DateTrunc",
    "Day",
    "DenseRank",
    "EndsWith",
    "Expression",
    "ExpMovingAvg",
    "First",
    "Floor",
    "FormatDate",
    "Greatest",
    "Hour",
    "IsNull",
    "Last",
    "Least",
    "Length",
    "Lit",
    "Lower",
    "Max",
    "Median",
    "Min",
    "Minute",
    "Mod",
    "Month",
    "NotNull",
    "Op",
    "ParseDate",
    "Pow",
    "Push",
    "Quantile",
    "Range",
    "Rank",
    "ReplaceAll",
    "Round",
    "Rows",
    "RowNumber",
    "Second",
    "Shift",
    "Size",
    "Slice",
    "Split",
    "Sqrt",
    "StartsWith",
    "Std",
    "StdPop",
    "Strip",
    "Sum",
    "Type",
    "Upper",
    "Weekday",
    "When",
    "WindowExpr",
    "Year",
    "sort_spec",
]


# What a call of this module accepts (spelled out). A field is a
# name, a field of a model or an expression (`agg.Col(...)`); a sort item is a
# field, "+field", "-field" or (field, 1 or -1). `Model.price` is a `float`
# for a type checker and a `FieldRef` at run time, so a field of a model has
# one named alias that is the only `Any` left (the same as `FieldRef = Any` in
# the query code).
_ModelField: TypeAlias = Any
_Field: TypeAlias = str | AggExpr | _ModelField
_SortItem: TypeAlias = str | _ModelField | tuple[str | _ModelField, int]
_Sort: TypeAlias = _SortItem | list[_SortItem] | tuple[_SortItem, ...]
_Partition: TypeAlias = (
    str | _ModelField | list[str | _ModelField] | tuple[str | _ModelField, ...]
)
_Bound: TypeAlias = int | float | Literal["unbounded", "current"]

WINDOW_AS_INPUT = (
    "a window value (.over(...)) cannot be the input of an accumulator, a "
    "shift, a size or another window. Make a column with it first: "
    "with_columns(total=agg.Sum('x').over(window='all')), then use "
    "agg.Col('total') as the input."
)


def _input(field: _Field) -> _Field:
    """The field an accumulator or a function reads, never a window value."""
    if isinstance(field, WindowExpr):
        raise QueryError(
            WINDOW_AS_INPUT,
            hint="Compute the window value in an earlier stage, then use its column here.",
        )
    if isinstance(field, str) and field.startswith("$"):
        raise QueryError(
            f"the field {field!r} starts with a dollar: it would be written "
            "as a variable (a second dollar)",
            hint=f"Write the field without the dollar: {field.lstrip('$')!r}.",
        )
    return field


def _check_sort_name(arg: Any) -> None:
    """A sort field has a name: `""`, `"-"` and `"+"` have none."""
    name = arg[0] if isinstance(arg, tuple) and arg else arg
    if isinstance(name, str | FieldRef) and not str(name).lstrip("+-").strip():
        raise QueryError(
            f"a sort field has no name: {str(name)!r}",
            hint='Write the field, for example "-price" or "region".',
        )


def sort_spec(args: _Sort) -> dict[str, int]:
    """
    A sort as `{field: 1 or -1}`. Accepts one item or a list of them, each
    `"+field"`, `"-field"`, `"field"`, `-Model.field` or `(field, direction)`.
    """
    items: list[Any] | tuple[Any, ...] = (
        args
        if isinstance(args, list | tuple)
        and not (len(args) == 2 and isinstance(args[1], int))
        else [args]
    )
    spec: dict[str, int] = {}
    for arg in items:
        _check_sort_name(arg)
        if isinstance(arg, tuple):
            if (
                len(arg) != 2
                or isinstance(arg[1], bool)
                or arg[1] not in (1, -1)
            ):
                raise QueryError(
                    f"a sort tuple is (field, direction) with a direction of "
                    f"1 or -1 (or SortDirection), got {arg!r}",
                    hint='Example: ("price", 1) or ("price", -1).',
                )
            key, direction = arg
            spec[str(key)] = int(direction)
        elif not isinstance(arg, (str, FieldRef)):
            raise QueryError(
                "sort takes a field name, '+field', '-field', a model field "
                f"or (field, direction), got a {type(arg).__name__}",
                hint='Example: sort="-price" or sort=("price", -1).',
            )
        elif arg and str(arg).startswith("-"):
            spec[str(arg)[1:]] = -1
        elif str(arg).startswith("+"):
            spec[str(arg)[1:]] = 1
        else:
            spec[str(arg)] = 1
    return spec


def _bound(value: _Bound, what: str) -> _Bound:
    if value in ("unbounded", "current"):
        return value
    if isinstance(value, int | float) and number_of(value) is not None:
        return value
    raise QueryError(
        f'{what} bounds are numbers, "unbounded" or "current", not {value!r}',
        hint='Write a number, "unbounded" or "current", for example (-2, "current").',
    )


def _ordered(low: _Bound, high: _Bound, what: str) -> None:
    if (
        isinstance(low, int | float)
        and isinstance(high, int | float)
        and low > high
    ):
        raise QueryError(
            f"{what}: the lower bound {low} is after the upper bound {high} "
            "(use a negative number for before)",
            hint="Write the lower bound first: (-2, 0), a negative number is before the row.",
        )


class Rows(Expression):
    """
    A window of rows around this one: `Rows(-2, 0)` is the two rows before
    and this one. A bound is a number (negative is before), `"current"` or
    `"unbounded"`. A pair such as `(-2, 0)` means the same.
    """

    def __init__(self, low: _Bound, high: _Bound) -> None:
        self.low = _bound(low, "Rows")
        self.high = _bound(high, "Rows")
        _ordered(self.low, self.high, "Rows")

    def compile(self) -> dict[str, Any]:
        return {"documents": [self.low, self.high]}


class Range(Expression):
    """
    A window by the value of the sort field, not by the number of rows:
    `Range(-7, 0, unit="day")` is the rows whose date is at most 7 days
    before this row, `Range(-10, 10)` the rows whose number is within 10.
    Bounds are as in `Rows`. `unit` (one of year, quarter, month, week, day,
    hour, minute, second, millisecond) is for a date sort field and is left
    out for a number. It needs one sort field of numbers or dates (MongoDB
    refuses an `_id`, which is an ObjectId).
    """

    def __init__(
        self, low: _Bound, high: _Bound, *, unit: str | None = None
    ) -> None:
        self.low = _bound(low, "Range")
        self.high = _bound(high, "Range")
        _ordered(self.low, self.high, "Range")
        if unit is not None and unit not in UNITS:
            raise QueryError(
                f"unit is one of {', '.join(UNITS)}, not {unit!r}",
                hint='Example: agg.Range(-7, 0, unit="day").',
            )
        self.unit = unit

    def compile(self) -> dict[str, Any]:
        window: dict[str, Any] = {"range": [self.low, self.high]}
        if self.unit is not None:
            window["unit"] = self.unit
        return window


_Window: TypeAlias = (
    Literal["running", "all"] | int | tuple[_Bound, _Bound] | Rows | Range
)


def _range(window: _Window) -> dict[str, Any]:
    if isinstance(window, Rows | Range):
        return window.compile()
    if window == "running":
        return {"documents": ["unbounded", "current"]}
    if window == "all":
        return {"documents": ["unbounded", "unbounded"]}
    if isinstance(window, int) and not isinstance(window, bool):
        if window < 1:
            raise QueryError(
                "a window of the last n rows needs n of 1 or more",
                hint="Example: window=3 for the last 3 rows.",
            )
        return {"documents": [-(window - 1), 0]}
    if isinstance(window, tuple) and len(window) == 2:
        return Rows(*window).compile()
    raise QueryError(
        'window is "running", "all", a number of rows, a pair like (-2, 0), '
        'agg.Rows(-2, 0) or agg.Range(-7, 0, unit="day")',
        hint='Example: .over(window="running") or .over(window=agg.Rows(-2, 0)).',
    )


def _over(
    operation: dict[str, Any],
    partition_by: _Partition | None,
    sort: _Sort | None,
    window: _Window | None,
    needs_sort: bool,
    one_sort_field: str | None = None,
    reads: Any = None,
) -> WindowExpr:
    partition = (
        ()
        if partition_by is None
        else tuple(str(p) for p in partition_by)
        if isinstance(partition_by, list | tuple)
        else (str(partition_by),)
    )
    order = sort_spec(sort) if sort is not None else None
    if window is not None:
        operation = {**operation, "window": _range(window)}
    if (needs_sort or window not in (None, "all")) and not order:
        raise QueryError(
            "this window needs a sort: a running, last n rows, Rows or "
            "Range window, a rank, a row number and a shift need one; "
            'a window over all rows ("all", or no window) does not',
            hint='Add sort="field" to .over(...), or use window="all".',
        )
    if one_sort_field and order and len(order) != 1:
        raise QueryError(
            f"{one_sort_field} takes one sort field, not {len(order)}: "
            "MongoDB ranks by exactly one sort key",
            hint='Use one sort key: .over(partition_by="region", '
            'sort="-amount"). A tie-break key is not supported in 3.0.',
        )
    if isinstance(window, Range) and order and len(order) != 1:
        raise QueryError(
            "a Range window needs one sort field (a number or a date), "
            f"not {len(order)}",
            hint='Sort by one field: .over(window=agg.Range(-7, 0, unit="day"), sort="date").',
        )
    return window_made_from(
        WindowExpr(operation, partition, order),
        (reads, partition_by, sort),
    )


class Accumulator(Expression):
    """
    Base class for `$group` accumulator expressions.
    """

    def post(self, name: str) -> Any | None:
        """
        An expression run on the grouped value `name` (`"$name"`) before it
        is returned, or `None` when the value is returned as it is.
        """
        return None

    def extra(self, name: str) -> dict[str, dict[str, Any]]:
        """
        More `$group` accumulators this one needs next to its own, by the
        field names they get. They are read by `post` and are not in the
        result. `name` is the result name.
        """
        return {}

    _sort_decides_the_value = False

    def over(
        self,
        *,
        partition_by: _Partition | None = None,
        sort: _Sort | None = None,
        window: _Window | None = None,
    ) -> WindowExpr:
        """
        The same accumulator as a column over a window of rows. `window` is
        `"running"` (from the first row to this one), `"all"`, a number of rows
        (this one and the n-1 before it), a pair like `(-2, 0)` (the same as
        `Rows(-2, 0)`) or `Range(-7, 0, unit="day")`, which goes by the value
        of the sort field instead of the number of rows. With no `window` the
        whole partition is used. A window over all rows needs no `sort`; a
        running, moving or Range one does, and a Range one needs exactly one.
        `First` and `Last` need a `sort` in any case.
        """
        return _over(
            self.compile(),
            partition_by,
            sort,
            window,
            self._sort_decides_the_value,
            reads=self,
        )


class _FieldAccumulator(Accumulator):
    _operator: str

    def __init__(self, field: _Field) -> None:
        # what was given, for a Frame to see which model a field belongs to
        self.source = field
        # A field, or an expression such as `When(...)`.
        self.field = (
            field if isinstance(field, AggExpr) else str(_input(field))
        )

    def compile(self) -> dict[str, Any]:
        if isinstance(self.field, AggExpr):
            return {self._operator: self.field.expr}
        return {self._operator: f"${self.field}"}


class Sum(_FieldAccumulator):
    """`{"$sum": "$field"}`"""

    _operator = "$sum"


class Avg(_FieldAccumulator):
    """`{"$avg": "$field"}`"""

    _operator = "$avg"


class Min(_FieldAccumulator):
    """`{"$min": "$field"}`"""

    _operator = "$min"


class Max(_FieldAccumulator):
    """`{"$max": "$field"}`"""

    _operator = "$max"


class First(_FieldAccumulator):
    """`{"$first": "$field"}`"""

    _sort_decides_the_value = True

    _operator = "$first"


class Last(_FieldAccumulator):
    """`{"$last": "$field"}`"""

    _sort_decides_the_value = True

    _operator = "$last"


class Push(_FieldAccumulator):
    """`{"$push": "$field"}`"""

    _operator = "$push"


class AddToSet(_FieldAccumulator):
    """`{"$addToSet": "$field"}`"""

    _operator = "$addToSet"


class Std(_FieldAccumulator):
    """`{"$stdDevSamp": "$field"}` - the sample standard deviation."""

    _operator = "$stdDevSamp"


class StdPop(_FieldAccumulator):
    """`{"$stdDevPop": "$field"}` - the population standard deviation."""

    _operator = "$stdDevPop"


def _source(field: _Field) -> Any:
    """What an accumulator reads: an expression, or a field as `"$path"`."""
    return (
        field.expr if isinstance(field, AggExpr) else field_path(_input(field))
    )


class _Pairs(Accumulator):
    """
    A statistic of two fields, from the rows where BOTH are numbers. MongoDB
    has no covariance accumulator for `$group` (only an expression and a
    window operator), so the sums of a pair are accumulated and the result is
    worked out from them.
    """

    _sums: tuple[str, ...] = ("sx", "sy", "sxy")
    _window_operator: str | None = None

    def __init__(self, x: _Field, y: _Field) -> None:
        self.source = (x, y)
        self.x = x if isinstance(x, AggExpr) else str(_input(x))
        self.y = y if isinstance(y, AggExpr) else str(_input(y))

    def _both(self) -> dict[str, Any]:
        return {
            "$and": [
                {"$isNumber": _source(self.x)},
                {"$isNumber": _source(self.y)},
            ]
        }

    def _sum_of(self, value: Any) -> dict[str, Any]:
        return {"$sum": {"$cond": [self._both(), value, 0]}}

    def compile(self) -> dict[str, Any]:
        # the number of pairs
        return self._sum_of(1)

    def extra(self, name: str) -> dict[str, dict[str, Any]]:
        x, y = _source(self.x), _source(self.y)
        values = {
            "sx": x,
            "sy": y,
            "sxy": {"$multiply": [x, y]},
            "sxx": {"$multiply": [x, x]},
            "syy": {"$multiply": [y, y]},
        }
        return {f"{name}__{k}": self._sum_of(values[k]) for k in self._sums}

    def over(
        self,
        *,
        partition_by: _Partition | None = None,
        sort: _Sort | None = None,
        window: _Window | None = None,
    ) -> WindowExpr:
        if self._window_operator is None:
            raise QueryError(
                f"{type(self).__name__} has no window form, MongoDB has no "
                "correlation operator for a window. Do it in two steps: "
                "make the columns Cov(x, y), Std(x) and Std(y) with "
                ".over(...), then divide in the next with_columns",
                hint="Make the columns with .over(...) in one with_columns and divide in the next.",
            )
        return _over(
            {self._window_operator: [_source(self.x), _source(self.y)]},
            partition_by,
            sort,
            window,
            False,
            reads=self,
        )

    def _centered(self, name: str) -> dict[str, Any]:
        """sxy - sx * sy / n, the sum of products of the deviations."""
        return {
            "$subtract": [
                f"{name}__sxy",
                {
                    "$divide": [
                        {"$multiply": [f"{name}__sx", f"{name}__sy"]},
                        name,
                    ]
                },
            ]
        }


class Cov(_Pairs):
    """
    The sample covariance of two fields, from the rows where both are numbers
    (null with fewer than two). In `group_by().agg()` it is worked out from
    sums, in a window it is `$covarianceSamp`.
    """

    _window_operator = "$covarianceSamp"

    def post(self, name: str) -> Any | None:
        return {
            "$cond": [
                {"$gte": [name, 2]},
                {"$divide": [self._centered(name), {"$subtract": [name, 1]}]},
                None,
            ]
        }


class CovPop(_Pairs):
    """
    The population covariance of two fields, from the rows where both are
    numbers (0 with one pair, null with none). In `group_by().agg()` it is
    worked out from sums, in a window it is `$covariancePop`.
    """

    _window_operator = "$covariancePop"

    def post(self, name: str) -> Any | None:
        return {
            "$cond": [
                {"$gte": [name, 1]},
                {"$divide": [self._centered(name), name]},
                None,
            ]
        }


class Corr(_Pairs):
    """
    The Pearson correlation of two fields, from the rows where both are
    numbers. It is null with fewer than two pairs, when one field is
    constant, and when the values are so large next to their spread that the
    sums cannot tell them apart (the result is never outside -1 and 1).
    There is no window form: make `Cov`, `Std` and `Std` columns and divide.

    It is worked out from sums, which loses precision when the values are
    much larger than their spread (a million against a spread of 0.001).
    """

    _sums = ("sx", "sy", "sxy", "sxx", "syy")

    def post(self, name: str) -> Any | None:
        n = name
        # n * sum(x*x) - sum(x)^2, the spread of a field times n squared
        spread_x = {
            "$subtract": [
                {"$multiply": [n, f"{n}__sxx"]},
                {"$multiply": [f"{n}__sx", f"{n}__sx"]},
            ]
        }
        spread_y = {
            "$subtract": [
                {"$multiply": [n, f"{n}__syy"]},
                {"$multiply": [f"{n}__sy", f"{n}__sy"]},
            ]
        }
        top = {
            "$subtract": [
                {"$multiply": [n, f"{n}__sxy"]},
                {"$multiply": [f"{n}__sx", f"{n}__sy"]},
            ]
        }
        # a spread this small next to the sums is rounding, not data
        small_x = {"$multiply": [{"$multiply": [n, f"{n}__sxx"]}, 1e-9]}
        small_y = {"$multiply": [{"$multiply": [n, f"{n}__syy"]}, 1e-9]}
        ratio = {"$divide": [top, {"$sqrt": {"$multiply": ["$$dx", "$$dy"]}}]}
        return {
            "$let": {
                "vars": {"dx": spread_x, "dy": spread_y},
                "in": {
                    "$cond": [
                        {
                            "$and": [
                                {"$gte": [n, 2]},
                                {"$gt": ["$$dx", small_x]},
                                {"$gt": ["$$dy", small_y]},
                            ]
                        },
                        {"$max": [-1, {"$min": [1, ratio]}]},
                        None,
                    ]
                },
            }
        }


class CountDistinct(Accumulator):
    """
    The number of distinct values of a field or an expression (all of them are
    kept).
    """

    def __init__(self, field: _Field) -> None:
        self.field = _input(field)

    def compile(self) -> dict[str, Any]:
        return {"$addToSet": _source(self.field)}

    def post(self, name: str) -> Any | None:
        return {"$size": name}

    def over(
        self,
        *,
        partition_by: _Partition | None = None,
        sort: _Sort | None = None,
        window: _Window | None = None,
    ) -> WindowExpr:
        raise QueryError(
            "CountDistinct has no window form, MongoDB cannot count distinct "
            "values in a window. Take the size of the distinct values "
            "instead: agg.Size over a column made with "
            "AddToSet(field).over(...)",
            hint="Example: agg.Size(AddToSet(Order.tier).over(...)).",
        )


class Median(Accumulator):
    """
    The median of the numbers of a field or an expression.

    It is exact by default, as in pandas and Polars: the values 47, 48, 49 and
    50 give 48.5, and the median of an even count is the mean of the two
    middle values. An exact median holds the values of every group in memory
    while the group is made, so a very large group (a result of more than 16
    MB for one group) fails: use `approximate=True` there. That is the
    `$median` of MongoDB 7.0 (t-digest), which answers one of the values and
    can be used in a window (`.over`); the exact median has no window form.
    """

    def __init__(self, field: _Field, *, approximate: bool = False) -> None:
        if not isinstance(approximate, bool):
            raise QueryError(
                f"approximate is True or False, got {approximate!r}",
                hint="Write Median(field, approximate=True) for the fast "
                "approximate median.",
            )
        self.field = _input(field)
        self.approximate = approximate

    def compile(self) -> dict[str, Any]:
        if self.approximate:
            return {
                "$median": {
                    "input": _source(self.field),
                    "method": "approximate",
                }
            }
        return {"$push": _source(self.field)}

    def post(self, name: str) -> Any | None:
        if self.approximate:
            return None
        numbers = {
            "$sortArray": {
                "input": {
                    "$filter": {
                        "input": name,
                        "as": "v",
                        "cond": {"$isNumber": "$$v"},
                    }
                },
                "sortBy": 1,
            }
        }
        lower = {"$floor": {"$divide": [{"$subtract": ["$$n", 1]}, 2]}}
        upper = {"$floor": {"$divide": ["$$n", 2]}}
        return {
            "$let": {
                "vars": {"s": numbers},
                "in": {
                    "$let": {
                        "vars": {"n": {"$size": "$$s"}},
                        "in": {
                            "$cond": [
                                {"$eq": ["$$n", 0]},
                                None,
                                {
                                    "$avg": [
                                        {"$arrayElemAt": ["$$s", lower]},
                                        {"$arrayElemAt": ["$$s", upper]},
                                    ]
                                },
                            ]
                        },
                    }
                },
            }
        }

    def over(
        self,
        *,
        partition_by: _Partition | None = None,
        sort: _Sort | None = None,
        window: _Window | None = None,
    ) -> WindowExpr:
        if not self.approximate:
            raise QueryError(
                "the exact Median has no window form: MongoDB has no exact "
                "median in a window; use Median(field, approximate=True)",
                hint="Use Median(field, approximate=True) in a window.",
            )
        return super().over(
            partition_by=partition_by, sort=sort, window=window
        )


class Quantile(Accumulator):
    """
    `$percentile` - an approximate quantile (MongoDB 7.0). `q` is a number
    between 0 and 1, or a list of them (the value is then a list). In a
    window (`.over`) the value is always a list.
    """

    def __init__(self, field: _Field, q: float | list[float]) -> None:
        self.field = _input(field)
        self.many = isinstance(q, list | tuple)
        self.q = list(q) if isinstance(q, list | tuple) else [q]
        if not self.q:
            raise QueryError(
                "q needs at least one number between 0 and 1, got an empty list",
                hint="Example: q=0.5 for the median, or q=[0.25, 0.75].",
            )
        for value in self.q:
            if (
                isinstance(value, bool)
                or not isinstance(value, int | float)
                or not 0 <= value <= 1
            ):
                raise QueryError(
                    f"q must be between 0 and 1, got {value!r}",
                    hint="Example: q=0.5 for the median.",
                )

    def compile(self) -> dict[str, Any]:
        return {
            "$percentile": {
                "input": _source(self.field),
                "p": self.q,
                "method": "approximate",
            }
        }

    def post(self, name: str) -> Any | None:
        return None if self.many else {"$arrayElemAt": [name, 0]}


class Count(Accumulator):
    """`{"$sum": 1}` - row count, takes no field."""

    def compile(self) -> dict[str, Any]:
        return {"$sum": 1}


class Size(AggExpr):
    """`{"$size": "$field"}` - the number of elements of an array field."""

    def __init__(self, field: _Field) -> None:
        super().__init__({"$size": field_path(_input(field))})


class ArraySum(AggExpr):
    """`{"$sum": "$items.qty"}` - the sum of a field over the elements."""

    def __init__(self, field: _Field) -> None:
        super().__init__({"$sum": field_path(_input(field))})


class When(AggExpr):
    """
    `$cond` in one call: the condition, the value when it holds, and the
    value when it does not. The condition is a comparison of expressions
    (`Size("items") > 2`) or a filter like the one of `find()`
    (`{"customer.tier": "gold"}`).
    """

    def __init__(
        self, condition: Any, then: Any, otherwise: Any = None
    ) -> None:
        super().__init__(
            {
                "$cond": [
                    condition_expr(condition),
                    self._operand(then),
                    self._operand(otherwise),
                ]
            }
        )


class _Ranking(Expression):
    _operator: str

    def compile(self) -> dict[str, Any]:
        return {self._operator: {}}

    def over(
        self, *, sort: _Sort, partition_by: _Partition | None = None
    ) -> WindowExpr:
        return _over(
            self.compile(),
            partition_by,
            sort,
            None,
            True,
            type(self).__name__,
            self,
        )


class Rank(_Ranking):
    """The rank of the row in its sort order; equal rows share a rank."""

    _operator = "$rank"


class DenseRank(_Ranking):
    """Like `Rank`, but the next rank follows without a gap."""

    _operator = "$denseRank"


class RowNumber(_Ranking):
    """The position of the row, 1 for the first."""

    _operator = "$documentNumber"


class Shift(Expression):
    """
    The value of a field `by` rows away (-1 is the row before, as `shift(1)`
    of Polars), `default` where there is no such row.
    """

    def __init__(
        self, field: _Field, by: int = -1, default: Any = None
    ) -> None:
        if isinstance(by, bool) or not isinstance(by, int):
            raise QueryError(
                f"by is a whole number of rows (-1 is the row before), got {by!r}",
                hint="Example: Shift(Order.price, by=-1).",
            )
        self.source = field
        self.field = str(_input(field))
        self.by = by
        self.default = AggExpr._operand(default)

    def compile(self) -> dict[str, Any]:
        shift: dict[str, Any] = {"output": f"${self.field}", "by": self.by}
        if self.default is not None:
            shift["default"] = self.default
        return {"$shift": shift}

    def over(
        self, *, sort: _Sort, partition_by: _Partition | None = None
    ) -> WindowExpr:
        return _over(
            self.compile(), partition_by, sort, None, True, reads=self
        )


class ExpMovingAvg(Expression):
    """
    The exponential moving average of a field over a sorted series: the
    newer a value, the more it weighs (`ewm_mean` of Polars,
    `$expMovingAvg`). Give `alpha`, the weight of the newest value
    (above 0, below 1), or `n`, a number of periods (`alpha` is then
    `2 / (n + 1)`). It takes no window: it always runs from the first row.
    """

    def __init__(
        self,
        field: _Field,
        *,
        alpha: float | None = None,
        n: int | None = None,
    ) -> None:
        if (alpha is None) == (n is None):
            raise QueryError(
                "ExpMovingAvg takes alpha (0 to 1, not including) or n "
                "(a number of periods), one of them",
                hint="Example: agg.ExpMovingAvg(Order.price, alpha=0.3) or n=10.",
            )
        if alpha is not None and (
            isinstance(alpha, bool)
            or not isinstance(alpha, int | float)
            or not 0 < alpha < 1
        ):
            raise QueryError(
                f"alpha is a number above 0 and below 1, got {alpha!r}",
                hint="Example: `alpha=0.3`.",
            )
        if n is not None and (
            isinstance(n, bool) or not isinstance(n, int) or n < 1
        ):
            raise QueryError(
                f"n is a whole number of 1 or more, got {n!r}",
                hint="Example: `n=10`.",
            )
        self.source = field
        self.field = str(_input(field))
        self.alpha = alpha
        self.n = n

    def compile(self) -> dict[str, Any]:
        spec: dict[str, Any] = {"input": f"${self.field}"}
        if self.alpha is not None:
            spec["alpha"] = self.alpha
        else:
            spec["N"] = self.n
        return {"$expMovingAvg": spec}

    def over(
        self, *, sort: _Sort, partition_by: _Partition | None = None
    ) -> WindowExpr:
        return _over(
            self.compile(), partition_by, sort, None, True, reads=self
        )


# the code is in the private home of this module; the names say they live here
publish(__name__, __all__)
