"""
The steps of a `Frame`, without any model class.

`PipelineBuilder` turns the calls of the Frame API into an aggregation
pipeline. It knows nothing about documents or a database, so the query
language can use it by collection name. It is internal: the public way in is
`Frame`, made from a document class (`Model.find().frame()`).
"""

import functools
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from typing import Any, Generic, Literal, Self, TypeVar, cast, get_args

from beanie._odm.expressions import AggExpr, RefusedOperators, window_reads
from beanie._odm.fields import FieldRef as FieldReference
from beanie._odm.functions import UNITS, refuse_dollar_field
from beanie._odm.operators.find.comparison import (
    FieldPath,
    safe_value,
)
from beanie._odm.operators.find.logical import joined_with_and
from beanie._odm.pipeline_rules import (
    refuse_javascript,
    refuse_pipeline_writes_and_javascript,
)
from beanie._odm.queries.chain import Evolving
from beanie._odm.queries.pivot import pivot_tail
from beanie._odm.queries.references import field_references
from beanie._odm.queries.sort_keys import Keys, combine, read_keys
from beanie._odm.queries.stage_copy import copied
from beanie._odm.stored_keys import REVISION_FIELD
from beanie._odm.utils.close_match import close_match, close_text
from beanie.agg import (
    Accumulator,
    Count,
    Expression,
    WindowExpr,
    sort_spec,
)
from beanie.exceptions import QueryError

B = TypeVar("B", bound="PipelineBuilder")
F = TypeVar("F", bound=Callable[..., Any])


# the steps that take the rows of another model: a class given to one of them
# is brought in, so its fields are accepted in the same call
_BRINGING = ("join", "lookup", "concat", "union")


def _step(method: F) -> F:
    """
    A step works on a copy of the Frame and returns it, so the Frame it was
    called on never changes (like a step of pandas or Polars). A step that
    fails leaves nothing behind: the copy is dropped. The function is marked
    `is_pipeline_step`: the code reader lists the steps from the mark.
    """

    @functools.wraps(method)
    def run(self: Any, *args: Any, **kwargs: Any) -> Any:
        self._check_owners((args, kwargs), method.__name__ in _BRINGING)
        return method(self._evolve(), *args, **kwargs)

    run.is_pipeline_step = True  # type: ignore[attr-defined]
    return cast(F, run)


def _owned_fields(value: Any) -> Iterator[FieldReference | FieldPath]:
    """
    The model fields inside the arguments of a step: a field, and the ones in
    lists, tuples, dictionaries, the comparisons of fields (`And`, `Or`
    included), the field an accumulator reads, and the fields inside an
    `agg` expression (`B.n + 1`, `agg.When(...)`): the expression keeps each
    field as a `FieldPath`, the text of the field with its model.
    """
    stack = [value]
    # the objects are kept, so that the id of a container that was freed is
    # never taken by another one that is then skipped (no test can force an id
    # to be reused, this comment is the only guard)
    seen: dict[int, Any] = {}
    while stack:
        item = stack.pop()
        if isinstance(item, FieldReference):
            yield item
            continue
        if isinstance(item, FieldPath):
            if item.owner is not None:
                yield item
            continue
        if id(item) in seen:
            continue
        seen[id(item)] = item
        # a comparison is also a mapping, so its parts are read first
        stack.extend(getattr(item, "expressions", ()))
        if hasattr(item, "field") and hasattr(item, "other"):
            stack.extend((item.field, item.other))
        if isinstance(item, Mapping):
            stack.extend(item.values())
        elif isinstance(item, list | tuple):
            stack.extend(item)
        elif isinstance(item, AggExpr):
            stack.append(item.expr)
        elif isinstance(item, WindowExpr):
            stack.append(window_reads(item))
        elif isinstance(item, Expression):
            # an accumulator or a function keeps the fields it was given
            stack.extend(getattr(item, "__dict__", {}).values())


FieldRef = Any
"""
A field of a model as a parameter: `Order.customer_id` is a field object at
run time, but an `int` for the type checker, so the type is not narrowed.
Text and `agg` expressions are accepted where each method says so.
"""

SortArg = Any


def ref(field: Any) -> Any:
    """A field name as `$name`; a `$ref` or an expression passes through."""
    if isinstance(field, dict | list):
        return field
    text = str(field)
    return text if text.startswith("$") else f"${text}"


def _operator_names(operator: Any) -> Iterator[str]:
    """The field names a comparison, or `And` and `Or` of them, reads."""
    for inner in getattr(operator, "expressions", ()):
        yield from _operator_names(inner)
    if hasattr(operator, "field") and hasattr(operator, "other"):
        for part in (operator.field, operator.other):
            if isinstance(part, FieldReference):
                yield str(part)


def _check_stage(stage: Any) -> None:
    """A raw stage is a mapping with one key, and the key is an operator
    (`$match`): the shape the server takes and `tail` reads."""
    if not isinstance(stage, Mapping):
        raise QueryError(
            f"raw_stage takes a mapping such as {{'$match': {{...}}}}, "
            f"got {type(stage).__name__}",
            hint="Pass one stage as a dict, for example raw_stage({'$match': {'plan': 'pro'}}).",
        )
    if len(stage) != 1:
        raise QueryError(
            f"raw_stage takes one stage with one key, got {len(stage)} "
            "keys: add one raw_stage call for each stage",
            hint="Call raw_stage once for each stage, in the order they should run.",
        )
    (key,) = stage
    if not isinstance(key, str) or not key.startswith("$"):
        raise QueryError(
            f"the key of a raw stage is an operator that starts with $ "
            f"('$match', '$limit'), got {key!r}",
            hint="Name the stage with its operator, for example {'$match': {...}} or {'$limit': 10}.",
        )


def _check_branch(name: str, build: Any) -> Callable[[Any], Any]:
    """A facet branch is a function from an empty Frame to a Frame."""
    if not callable(build):
        raise QueryError(
            f"facet branch {name!r} must be a function that takes a Frame "
            f"and returns it with steps added, got {type(build).__name__}",
            hint="Pass a function such as lambda f: f.filter(...).select(...); it gets an empty Frame and returns it with steps added.",
        )
    return cast("Callable[[Any], Any]", build)


def _check_built(name: str, built: Any) -> None:
    """What a facet branch returned must be a Frame (a builder), not
    nothing and not a step that waits for `.agg()`."""
    if isinstance(built, PipelineBuilder):
        return
    hint = (
        " (did you forget .agg(...) after group_by or bucket?)"
        if isinstance(built, FrameGroupBy | FrameBucketBy)
        else ""
    )
    raise QueryError(
        f"facet branch {name!r} returns {type(built).__name__}, not a "
        f"Frame{hint}: return the Frame the steps were added to",
        hint="Write the branch as a function that ends with the Frame it was given: lambda f: f.filter(...).select(...); after group_by or bucket call .agg(...) before returning it.",
    )


def _as_fields(value: Any) -> list[Any]:
    """One field or several, as a list: a text (also a field of a model) is
    one field, not its letters; a list or a tuple is its items; any other type
    is refused."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, list | tuple):
        return list(value)
    raise QueryError(
        f"expected a field name, a field, or a list or tuple of them, got "
        f"{type(value).__name__} ({value!r}); for example "
        "'price' or ['price', 'volume']",
        hint="Pass one field name, or a list of them: 'price' or ['price', 'volume'].",
    )


WINDOW_LEFT = (
    "a window value (.over(...)) cannot be used in this step. Make a column "
    "with it first: with_columns(total=agg.Sum('x').over(window='all')), "
    "then use agg.Col('total') in the step."
)
WINDOW_IN_WINDOW = (
    "a window value (.over(...)) cannot be inside another window. Make a "
    "column with the inner one first: "
    "with_columns(total=agg.Sum('x').over(window='all')), then use "
    "agg.Col('total') in the outer window."
)


def _refuse_window_left(item: Any) -> None:
    """A window value that is still inside a step (not a column made with it
    first) has no place there: refused when the step is written and again
    when the stages are read."""
    if _holds_window(item):
        raise QueryError(
            WINDOW_LEFT,
            hint="Make a column with the window first, for example with_columns(total=agg.Sum('x').over(window='all')), then use agg.Col('total') in the step.",
        )


def _windows_in(item: Any) -> Iterator[WindowExpr]:
    """The window values inside an argument of `filter` (an expression, an
    operator or a dictionary)."""
    if isinstance(item, WindowExpr):
        yield item
    elif isinstance(item, AggExpr):
        yield from _windows_in(item.expr)
    elif isinstance(item, Mapping):
        for value in item.values():
            yield from _windows_in(value)
    elif isinstance(item, list | tuple):
        for value in item:
            yield from _windows_in(value)


def _holds_window(item: Any) -> bool:
    """Whether a window value sits somewhere inside a compiled value."""
    if isinstance(item, WindowExpr):
        return True
    if isinstance(item, Mapping):
        return any(_holds_window(value) for value in item.values())
    if isinstance(item, list | tuple):
        return any(_holds_window(value) for value in item)
    return False


def _refuse_window_in_window(window: WindowExpr) -> None:
    """A window whose input holds another window."""
    if _holds_window(window.operation):
        raise QueryError(
            WINDOW_IN_WINDOW,
            hint="Make a column with the window first, for example with_columns(total=agg.Sum('x').over(window='all')), then use agg.Col('total') in this step.",
        )


def _holds_expression(item: Any) -> bool:
    """Whether an agg expression, a window or a field sits somewhere inside a
    value."""
    if isinstance(item, AggExpr | WindowExpr | FieldReference):
        return True
    if isinstance(item, Mapping):
        return any(_holds_expression(value) for value in item.values())
    if isinstance(item, list | tuple):
        return any(_holds_expression(value) for value in item)
    return False


def _refuse_window_outside_expr(query: Any, expr_ok: bool = True) -> None:
    """A window value in a filter written as a dictionary works only inside
    `$expr`, and the server takes `$expr` only at the top level or inside
    `$and`, `$or`, `$nor`; anywhere else the window would be compared as
    text."""
    if isinstance(query, WindowExpr):
        raise QueryError(
            "a window value (.over(...)) in a filter dictionary must be "
            "inside $expr (at the top level, or inside $and, $or, $nor), for "
            "example {'$expr': {'$gt': ['$price', window]}}, or write the "
            "comparison with the fields and the window: Model.price > window",
            hint="Move the comparison inside $expr, for example {'$expr': {'$gt': ['$price', window]}}, or write it with fields: Model.price > window.",
        )
    if isinstance(query, Mapping):
        for key, value in query.items():
            if key == "$expr" and expr_ok:
                continue
            _refuse_window_outside_expr(
                value, expr_ok and key in ("$and", "$or", "$nor")
            )
    elif isinstance(query, list | tuple):
        for value in query:
            _refuse_window_outside_expr(value, expr_ok)


KeepRow = Literal["first", "last"]
DensifyBounds = Literal["full", "partition"]


class _Lifter:
    """
    Takes the window values out of the compiled values of one step: each one
    becomes a reference to a temporary column, and the windows are kept to be
    computed in a stage before the step. The same window written twice
    gets one column.
    """

    def __init__(self, builder: "PipelineBuilder") -> None:
        self._builder = builder
        self.found: dict[str, WindowExpr] = {}
        self._named: dict[str, str] = {}

    def walk(self, item: Any) -> Any:
        if not _holds_window(item):
            return item
        if isinstance(item, WindowExpr):
            return "$" + self._column(item)
        if isinstance(item, Mapping):
            return {key: self.walk(value) for key, value in item.items()}
        return [self.walk(value) for value in item]

    def _column(self, window: WindowExpr) -> str:
        _refuse_window_in_window(window)
        key = repr((window.group, window.operation))
        name = self._named.get(key)
        if name is None:
            name = self._builder._temporary_name()
            self._named[key] = name
            self.found[name] = window
        return name


def _summary(accumulators: Mapping[str, Accumulator]) -> dict[str, Any]:
    """
    The `$project` entries of the results, after their `post` step. Each is
    an expression, even when it only reads the value: MongoDB puts a plain
    `1` before the computed fields, which would move the keys to the end.
    """
    return {
        name: accumulator.post(f"${name}") or f"${name}"
        for name, accumulator in accumulators.items()
    }


def _whole(what: str, value: Any, least: int) -> int:
    """A whole number of at least `least`, or a `QueryError` that says so."""
    if not isinstance(value, int) or isinstance(value, bool) or value < least:
        need = (
            "a positive whole number"
            if least == 1
            else f"a whole number of {least} or more"
        )
        raise QueryError(
            f"{what} needs {need}, got {value!r}",
            hint=f"Pass a whole number as the value of {what}, for example 10.",
        )
    return value


def _check_unit(unit: Any) -> None:
    if unit not in UNITS:
        raise QueryError(
            f"unit must be one of {', '.join(UNITS)}, got {unit!r}",
            hint="Use one of the units named in the message, for example 'day'.",
        )


def _check_accumulators(
    accumulators: Mapping[str, Any], what: str = "{name}"
) -> None:
    for name, accumulator in accumulators.items():
        if not isinstance(accumulator, Accumulator):
            raise QueryError(
                f"{what.format(name=name)} must be an accumulator such as "
                f"agg.Count(), got {accumulator!r}; a plain value or an "
                "expression goes to with_columns",
                hint="Use an accumulator such as agg.Sum('x') or agg.Count(); to compute a plain value or an expression use with_columns first.",
            )


class _Names:
    """A set of column names that keeps the order they were added in."""

    def __init__(self, names: Iterable[str] = ()) -> None:
        self._names: dict[str, None] = dict.fromkeys(names)

    def add(self, name: str) -> None:
        self._names.setdefault(name)

    def discard(self, name: str) -> None:
        self._names.pop(name, None)

    def __contains__(self, name: object) -> bool:
        return name in self._names

    def __iter__(self) -> Iterator[str]:
        return iter(self._names)


def _compile(accumulators: Mapping[str, Accumulator]) -> dict[str, Any]:
    """
    The `$group` fields of the accumulators: each one, and the hidden sums
    some of them need (`Accumulator.extra`).
    """
    _check_accumulators(accumulators)
    compiled: dict[str, Any] = {}
    for name, accumulator in accumulators.items():
        compiled[name] = accumulator.compile()
        for hidden, expression in accumulator.extra(name).items():
            if hidden in accumulators:
                raise QueryError(
                    f"the name '{hidden}' is taken by a hidden sum of "
                    f"'{name}', use another name",
                    hint=f"Rename the accumulator '{hidden}'; its name is used for the hidden sum of '{name}'.",
                )
            compiled[hidden] = expression
    return compiled


class FrameGroupBy(Generic[B]):
    """
    Intermediate object returned by `Frame.group_by(...)`. Call `.agg(...)`
    on it to complete the `$group` stage.
    """

    def __init__(
        self,
        frame: B,
        keys: list[tuple[str, Any]],
        *,
        default_count: bool = False,
        order: dict[str, int] | None = None,
    ) -> None:
        self._frame = frame
        # (result name, field path or an expression)
        self._keys = keys
        self._default_count = default_count
        self._order = order

    def agg(self, **accumulators: Accumulator) -> B:
        """
        Complete the `$group` stage. Each keyword becomes an output field
        computed by its accumulator (see `beanie.agg`).

        MongoDB nests the grouping key(s) under `_id` - this un-mangles
        that back onto the key names, so the result looks like a normal row
        of columns rather than a Mongo `_id` blob. The result is a new Frame
        each time; the Frame the group came from does not change.
        """
        self._frame._check_owners(((), accumulators))
        return self._apply(self._frame._evolve(), accumulators)

    def _apply(self, frame: B, accumulators: Mapping[str, Accumulator]) -> B:
        """The stages of the group, added to `frame` itself."""
        if not accumulators and self._default_count:
            accumulators = {"count": Count()}
        names = [name for name, _ in self._keys]
        if "_id" in accumulators:
            raise QueryError(
                "an accumulator cannot be named '_id': it would replace the "
                "key of the group; give it another name",
                hint="Name the accumulator something else, for example total; the key of the group is _id.",
            )
        for name in accumulators:
            if name in names:
                raise QueryError(
                    f"the name '{name}' is used twice (as a key and as a "
                    "result)",
                    hint="Give the key and the result different names.",
                )
        compiled = _compile(accumulators)
        for expression in compiled.values():
            frame._check_expression(expression)
        group_stage = {
            "_id": {name: ref(path) for name, path in self._keys}
            if self._keys
            else None,
            **compiled,
        }
        project_stage: dict[str, Any] = {"_id": 0}
        for name in names:
            project_stage[name] = f"$_id.{name}"
        project_stage.update(_summary(accumulators))

        frame._stages.append({"$group": group_stage})
        frame._stages.append({"$project": project_stage})
        frame._reset_columns([*names, *accumulators])
        frame._grouped = {*names, *accumulators}
        if self._order:
            frame._stages.append({"$sort": self._order})
        return frame


class FrameBucketBy(Generic[B]):
    """
    Returned by `Frame.bucket(...)`. Call `.agg(...)` to complete the
    `$bucket` or `$bucketAuto` stage.
    """

    def __init__(self, frame: B, stage: dict[str, Any], *, auto: bool) -> None:
        self._frame = frame
        self._stage = stage
        self._auto = auto

    def agg(self, **accumulators: Accumulator) -> B:
        """
        Each keyword becomes an output field; none means a count. The result
        is a new Frame each time; the Frame the buckets came from does not
        change.
        """
        self._frame._check_owners(((), accumulators))
        frame = self._frame._evolve()
        if not accumulators:
            accumulators = {"count": Count()}
        output = _compile(accumulators)
        for expression in output.values():
            frame._check_expression(expression)
        project: dict[str, Any] = {"_id": 0}
        if self._auto:
            project["bucket_min"] = "$_id.min"
            project["bucket_max"] = "$_id.max"
        else:
            project["bucket"] = "$_id"
        project.update(_summary(accumulators))
        head = "$bucketAuto" if self._auto else "$bucket"
        frame._reset_columns(
            [
                *(["bucket_min", "bucket_max"] if self._auto else ["bucket"]),
                *accumulators,
            ]
        )
        frame._stages.append({head: {**self._stage, "output": output}})
        frame._stages.append({"$project": project})
        return frame


class PipelineBuilder(RefusedOperators, Evolving):
    """Chainable steps that build an aggregation pipeline."""

    # what a Frame and a `NamedBuilder` give (typing only; a bare builder is
    # never the other side of a step and has no spare name to look up): the
    # collection read, and the stored name of a model field
    _own_collection: Callable[[], str]
    _stored_as: Callable[[str], str | None]

    def __init__(self) -> None:
        self._stages: list[dict[str, Any]] = []
        self._pending_filters: list[Mapping[str, Any] | bool] = []
        # True for the builder of a facet branch, see count()
        self._in_facet = False
        # the names a text may use now, None when they are not known (a bare
        # builder, or after a step whose columns depend on the data)
        self._columns: _Names | None = None
        # names the model accepts but a result does not have (`id` for
        # `_id`), they are in `_columns` and not in `columns`
        self._spare: set[str] = set()
        # True while rows may have fields the names do not list (a model
        # with child models), `columns` is then not known
        self._open = False
        # names that steps wrote, they hide a model field of the same name
        self._made: set[str] = set()
        # the columns a group made (its keys and accumulators), for the hint
        # of a text that names one of them
        self._grouped: set[str] = set()
        # how many temporary columns the steps made for a window value
        self._temporary = 0
        # the stage of the last run of sort() calls and its keys; the run is
        # open only while that stage is the last one of the pipeline
        self._sort_stage: dict[str, Any] | None = None
        self._sort_keys: Keys = []
        # the links a Frame has opened (a plain builder opens none)
        self._opened: set[str] = set()
        # the models whose fields this builder accepts: its own, and the ones
        # a join, lookup or concat brought in by class. Empty for a bare
        # builder, which checks nothing.
        self._models: tuple[type, ...] = ()

    def _evolve(self, **changes: Any) -> Self:
        """
        The next builder, to take a step on: the lists and sets are its own,
        what is held by reference (a model, a database, a session, the stages
        themselves, which no step changes once added) is shared. The one way
        to make the next query (`Evolving._evolve`), with the containers of
        the steps made new.
        """
        new = super()._evolve()
        new._stages = list(self._stages)
        new._pending_filters = list(self._pending_filters)
        new._columns = None if self._columns is None else _Names(self._columns)
        new._spare = set(self._spare)
        new._made = set(self._made)
        new._grouped = set(self._grouped)
        new._opened = set(self._opened)
        new._sort_keys = list(self._sort_keys)
        for name, value in changes.items():
            setattr(new, name, value)
        return new

    # What depends on the kind of builder; a Frame answers from its model.

    def _encode(self, query: Mapping[str, Any]) -> dict[str, Any]:
        """Make a filter ready for the database."""
        return dict(query)

    def _bring(self, other: Any) -> None:
        """A step took the rows of `other` (a model, or a Frame with its own
        models): its fields are now accepted."""
        if isinstance(other, PipelineBuilder):
            self._models = (*self._models, *other._models)
        elif isinstance(other, type):
            self._models = (*self._models, other)

    def _check_owners(self, arguments: Any, brings: bool = False) -> None:
        """Refuse a field of a model that this Frame does not read (it would
        be taken as a column of its own model)."""
        if not self._models:
            return
        # a model given to the same step (join, lookup, concat) is brought in
        # by that step, so its fields are accepted in the same call
        given = self._models
        args, kwargs = arguments
        for value in (*args, *kwargs.values()) if brings else ():
            if isinstance(value, type):
                given = (*given, value)
            elif isinstance(value, PipelineBuilder):
                given = (*given, *value._models)
        for field in _owned_fields(arguments):
            owner = (
                field.owner if isinstance(field, FieldPath) else field._owner
            )
            if owner is None or any(
                issubclass(owner, model) or issubclass(model, owner)
                for model in given
            ):
                continue
            reads = ", ".join(model.__name__ for model in self._models)
            raise QueryError(
                f"the field {str(field).lstrip('$')!r} belongs to {owner.__name__}, but "
                f"this Frame reads {reads}. Bring {owner.__name__} in first "
                "(join, lookup or concat), or write the column as text",
                hint=f"Bring {owner.__name__} into this Frame first with join, lookup or concat, or write the column name as text.",
            )

    def _collection_of(self, other: Any) -> str:
        """The collection a join reads."""
        if not isinstance(other, str):
            raise QueryError(
                "a bare builder has no models: give a collection name, got "
                f"{type(other).__name__}",
                hint="Pass the name of a collection as text, for example join('orders', left_on='order_id'); a bare builder has no models.",
            )
        return other

    def _label_of(self, other: Any) -> str:
        """The default name of the joined field."""
        return str(other)

    def _hide_deleted_of(
        self, other: Any, with_deleted: bool
    ) -> list[dict[str, Any]]:
        """
        The stages that leave the rows of `other` that are marked deleted out
        of what a join, a lookup or a concat adds. A bare builder has no
        models, so there is nothing to hide and `with_deleted` has no meaning.
        """
        if with_deleted:
            raise QueryError(
                "with_deleted is for a model with soft delete; a collection "
                "given by name is not filtered, so there is nothing to bring "
                "back",
                hint="Remove with_deleted=True, or pass a model with soft delete instead of a collection name.",
            )
        return []

    def _field_kind(self, name: str) -> Literal["date", "number"] | None:
        """`"date"` or `"number"` when the model says that the column `name`
        is one, `None` when it is not known (a bare builder, a column a step
        made, a path)."""
        return None

    def _reads(self, name: str) -> None:
        """A step reads this path. A Frame opens a link that it goes inside."""

    def _names(self) -> set[str]:
        """The names a text may use now."""
        return self._made if self._columns is None else set(self._columns)

    def _reset_columns(self, names: Iterable[str] | None) -> None:
        """A step replaced the columns, `None` means they are not known."""
        self._spare = set()
        self._open = False
        self._grouped = set()
        if names is None:
            self._columns = None
            self._made = set()
            return
        self._columns = _Names(names)
        self._made = set(self._columns)

    @property
    def columns(self) -> list[str] | None:
        """
        The names of the columns the result has, in the order of the result,
        or `None` when they depend on the data (after `pivot`, `concat` or
        `raw_stage`, for a model that takes extra fields or has child models,
        or for a bare builder). A model field that is a nested model is one column.
        """
        if self._columns is None or self._open:
            return None
        return [name for name in self._columns if name not in self._spare]

    def _add_column(self, name: str) -> None:
        self._made.add(name)
        if self._columns is not None:
            self._columns.add(name)

    def _drop_column(self, name: str) -> None:
        self._made.discard(name)
        if self._columns is not None:
            self._columns.discard(name)

    def _column_name(self, name: Any, *, existing: bool = True) -> str:
        """
        The name of a column a step takes: a model field or plain text, and
        nothing else (the text of any other object would be written into the
        pipeline as a field name). A text name must be a field of the model
        or a column that an earlier step made, so a typo is an error and not
        an empty result; every name passes while the columns are not known.
        `existing=False` is for a name this step makes or a field of another
        collection: only its kind is checked.
        """
        if not isinstance(name, FieldReference | str):
            raise QueryError(
                f"a column is named by text or a model field, not "
                f"{type(name).__name__}; allowed: a field name or a model "
                "field",
                hint="Pass the name of a field as text, for example "
                "'country', or a model field such as Product.country.",
            )
        if not existing:
            return str(name)
        if isinstance(name, FieldReference):
            self._reads(str(name))
            return str(name)
        refuse_dollar_field(name)
        self._reads(name)
        if self._columns is None:
            return name
        root = name.split(".")[0]
        if root not in self._columns:
            known = [n for n in self._columns if n not in self._spare]
            raise QueryError(
                f"{name!r} is not a field of the model or a column of an "
                f"earlier step{close_text(close_match(root, known))}",
                hint="Check the spelling against the fields of the model and the columns of the earlier steps.",
            )
        if root in self._spare and root not in self._made:
            # the Python name of a field with an alias, or `id`: the model
            # knows it, the rows do not have it (one rule for every model,
            # also one with child models)
            revision = self._stored_as(REVISION_FIELD)
            # a model without revisions has both names of the field as spare
            # names; one that keeps revisions has its stored name as a column
            if (
                root in (REVISION_FIELD, revision)
                and (revision or REVISION_FIELD) in self._spare
            ):
                raise QueryError(
                    f"{root!r} is not a column of the result: the model "
                    "keeps no revision (use_revision is off)",
                    hint="Turn use_revision on in the Settings of the model, "
                    "or leave the revision out of the step.",
                )
            stored = self._stored_as(root)
            where = f", the field is stored as {stored!r}" if stored else ""
            write = (
                f"write the model field or {stored!r}"
                if stored
                else "write the model field"
            )
            raise QueryError(
                f"{root!r} is not a column of the result{where}; {write}",
                hint=(
                    f"Write the stored name {stored!r} or the model field "
                    f"itself, for example Model.{root}."
                    if stored
                    else "Write the model field itself, for example "
                    f"Model.{root}, or leave the name out."
                ),
            )
        return name

    def _check_expression(
        self, expression: Any, making: Iterable[str] = ()
    ) -> None:
        """
        The fields a compiled expression reads must exist, as a text name
        must (`agg.Sum("totl")` is an error and not a column of zeros). It
        reads at the point where the step is written, so a column made by the
        same step (`making`) is not there yet, as in the database. Nothing is
        checked while the columns are not known.
        """
        if self._columns is None:
            return
        for path in field_references(expression):
            self._check_read(path, making)

    def _check_read(self, name: str, making: Iterable[str]) -> None:
        """A name a step reads. One that the same step makes is not there."""
        try:
            self._column_name(name)
        except QueryError:
            root = name.split(".")[0]
            if root in making:
                raise QueryError(
                    f"'{root}' is made by this same step, so it is not there "
                    "yet. Make it in one step and use it in the next.",
                    hint="Make the column in one step and read it in the next.",
                ) from None
            raise

    def _value(
        self,
        value: Any,
        *,
        project: bool = False,
        making: Iterable[str] = (),
    ) -> Any:
        """
        A keyword value of `select`, `with_columns` or `fill_null`, one rule
        for all three: a model field, an agg expression or `agg.Col` is a
        reference, anything else is a value. Text that names a field of the
        model is refused, it is most likely a field that was meant to be read.
        `project` is for `$project`, where 0 and 1 would be flags.
        """
        if isinstance(value, AggExpr):
            self._check_expression(value.expr, making)
            return value.expr
        if isinstance(value, FieldReference):
            return f"${value}"
        if isinstance(value, str):
            root = value.split(".")[0]
            if root in self._grouped and root in self._names():
                raise QueryError(
                    f"{root!r} is a column of the group, and a plain text is "
                    f"a value here. To read the column use agg.Col({root!r}), "
                    f"to write the text use agg.Lit({value!r}).",
                    hint="Use agg.Col(name) to read the column, or agg.Lit(text) to write the text.",
                )
            if root in self._names():
                raise QueryError(
                    f"{value!r} is a field of the model, and a plain text is "
                    f"a value here. To read the field use agg.Col({value!r}) "
                    f"or the model attribute, to write the text use "
                    f"agg.Lit({value!r}).",
                    hint="Use agg.Col(name) to read the field, or agg.Lit(text) to write the text.",
                )
            return {"$literal": value} if value.startswith("$") else value
        if project and isinstance(value, bool | int | float):
            return {"$literal": value}
        if isinstance(value, Mapping | list | tuple):
            safe = safe_value(
                "A column value",
                value,
                "To use an operator build the expression with the agg "
                "functions, for example agg.Size(Product.tags).",
            )
            if project and not _holds_expression(value):
                # in `$project` a dict would be a nested projection. The
                # value was only checked above: `$literal` keeps it as it
                # is, a `$` text included, so it must not be escaped twice.
                return {"$literal": value}
            return safe
        return value

    def _branch(self) -> Self:
        """An empty builder of the same kind, for a branch of a facet."""
        return type(self)()

    def _temporary_name(self) -> str:
        """The name of a temporary column, one no step or model uses."""
        while True:
            self._temporary += 1
            name = f"__window_{self._temporary}"
            if name not in self._made and (
                self._columns is None or name not in self._columns
            ):
                return name

    def _stored_key(self, key: str) -> str:
        """The key of a filter as it is stored: a builder that knows the links
        of its model rewrites the `_id` of a link that is not opened."""
        return key

    def _stored_keys(self, query: Mapping[Any, Any]) -> dict[Any, Any]:
        """`query` with `_stored_key` applied to every field name, also inside
        `$and`, `$or` and `$nor`; the operators and the values stay."""
        stored: dict[Any, Any] = {}
        for key, value in query.items():
            if key in ("$and", "$or", "$nor") and isinstance(
                value, list | tuple
            ):
                stored[key] = [self._stored_keys(part) for part in value]
            elif isinstance(key, str) and not key.startswith("$"):
                stored[self._stored_key(key)] = value
            else:
                stored[key] = value
        return stored

    def _flush_filters(self) -> None:
        if self._pending_filters:
            lifter = _Lifter(self)
            query = self._stored_keys(
                lifter.walk(joined_with_and(self._pending_filters))
            )
            self._add_windows(lifter.found)
            self._stages.append({"$match": self._encode(query)})
            if lifter.found:
                self._stages.append({"$unset": list(lifter.found)})
            self._pending_filters = []

    @_step
    def filter(self, *conditions: Mapping[str, Any] | AggExpr | bool) -> Self:
        """
        Add filter criteria - `$match`. Reuses exactly what `Document.find()`
        accepts (`FieldRef` comparisons, `beanie.operators`), and also a
        comparison of expressions such as `agg.Size(Order.items) > 2`. Multiple
        `.filter()` calls AND together into one `$match`.
        """
        for arg in conditions:
            if isinstance(arg, bool) or not isinstance(arg, Mapping | AggExpr):
                # a bool is in the annotation because a type checker reads
                # `Model.field == 1` as one; a real bool means that two plain
                # values were compared, and it is not a condition
                raise QueryError(
                    "filter takes a mapping (a dict, a Beanie operator or a "
                    "comparison of fields) or an agg expression, got "
                    f"{type(arg).__name__}: write the condition as "
                    "Model.field > 5 or {'field': {'$gt': 5}}",
                    hint="Write the condition as Model.field > 5 or {'field': {'$gt': 5}}.",
                )
            if isinstance(arg, Mapping):
                refuse_javascript("filter", arg)
                _refuse_window_outside_expr(arg)
            for name in _operator_names(arg):
                self._reads(name)
            if isinstance(arg, Mapping):
                self._check_filter_keys(arg)
            else:
                self._check_expression(arg.expr)
            for window in _windows_in(arg):
                self._check_window_names(window)
        self._pending_filters.extend(
            {"$expr": copied(arg.expr)}
            if isinstance(arg, AggExpr)
            else copied(arg)
            for arg in conditions
        )
        return self

    def _check_filter_keys(self, query: Mapping[str, Any]) -> None:
        """
        The field names of a filter written as a dictionary, also inside
        `$and`, `$or` and `$nor`. Other operators (`$expr`, `$text`) are
        left alone.
        """
        for key, value in query.items():
            if isinstance(key, FieldReference):
                self._column_name(key)
                continue
            if not isinstance(key, str):
                raise QueryError(
                    f"the keys of a filter are text (field names), got {key!r}",
                    hint="Use field names as text keys, or comparisons such as Model.field == 1.",
                )
            if key in ("$and", "$or", "$nor"):
                example = f"{{'{key}': [{{'owner': 'a'}}, {{'spent': {{'$gt': 1}}}}]}}"
                if not isinstance(value, list | tuple):
                    raise QueryError(
                        f"{key} takes a list of filters, got "
                        f"{type(value).__name__}",
                        hint=f"Write a list of filters, for example {example}.",
                    )
                for part in value:
                    if not isinstance(part, Mapping):
                        raise QueryError(
                            f"every part of {key} is a filter (a dictionary), "
                            f"got {type(part).__name__}",
                            hint=f"Write each part as a dictionary, for example {example}.",
                        )
                    self._check_filter_keys(part)
            elif not key.startswith("$"):
                self._column_name(key)

    @_step
    def select(self, *fields: FieldRef, **named: Any) -> Self:
        """
        Narrow the output to exactly the given fields - `$project`. A keyword
        makes a new column from a field, a path or an expression:
        `select("name", amount=Order.total, loud=agg.Upper(Order.name))`.
        Plain text and numbers in a keyword are values, see `with_columns`.
        """
        if not fields and not named:
            raise QueryError(
                "select needs at least one field",
                hint="Name the fields to keep, for example select('name', 'price').",
            )
        spec: dict[str, Any] = {str(self._column_name(f)): 1 for f in fields}
        lifter = _Lifter(self)
        for name, value in named.items():
            spec[name] = lifter.walk(
                self._value(value, project=True, making=named)
            )
        if lifter.found:
            self._flush_filters()
            for window in lifter.found.values():
                self._check_window_names(window, named)
            self._add_windows(lifter.found)
        if self._columns is None:
            self._made.update(named)
        else:
            # a field keeps its place in the document, a computed column
            # comes after the fields, in the order it was written
            # (a computed column that names an existing one takes its place)
            chosen = {n.split(".")[0] for n in spec}
            kept = [c for c in self._columns if c in chosen and c != "_id"]
            # `_id` stays in front only while the rows still have it (a group
            # drops it)
            lead = ["_id"] if "_id" in self._columns else []
            self._reset_columns(
                [
                    *lead,
                    *kept,
                    *(n for n in named if n != "_id" and n not in kept),
                ]
            )
        return self._project(spec)

    def _project(self, spec: dict[str, Any]) -> Self:
        """`$project` with a spec that may rename, compute or hide fields."""
        self._flush_filters()
        self._stages.append({"$project": spec})
        return self

    @_step
    def with_columns(self, **fields: Any) -> Self:
        """
        Add/overwrite computed fields, keeping the rest - `$set`.
        Values may be literals, `FieldRef`s (copies another field),
        or `AggExpr`s built via arithmetic on a `FieldRef`
        (e.g. `Product.price * 0.9`). Plain text is a value; text that names
        a field of the model raises `QueryError`, read a field with the
        model attribute or `agg.Col("path")`, write such a text with
        `agg.Lit("text")`. `select` and `fill_null` follow the same rule.
        """
        self._flush_filters()
        windows = {
            name: value
            for name, value in fields.items()
            if isinstance(value, WindowExpr)
        }
        fields = {
            name: value
            for name, value in fields.items()
            if name not in windows
        }
        making = [*fields, *windows]
        for window in windows.values():
            self._check_window_names(window, making)
        lifter = _Lifter(self)
        compiled = {
            name: lifter.walk(self._value(value, making=making))
            for name, value in fields.items()
        }
        for window in lifter.found.values():
            self._check_window_names(window, making)
        self._add_windows(lifter.found)
        for name in fields:
            self._add_column(name)
        if compiled:
            self._stages.append({"$set": compiled})
        for name in windows:
            self._add_column(name)
        self._add_windows(windows)
        if lifter.found:
            self._stages.append({"$unset": list(lifter.found)})
        return self

    def _check_window_names(
        self, window: WindowExpr, making: Iterable[str] = ()
    ) -> None:
        """The sort, the partition and the input of a window use names."""
        _refuse_window_in_window(window)
        for name in window.sort or {}:
            self._check_read(name, making)
        for part in window.partition_by:
            self._check_read(
                part[1] if isinstance(part, tuple) else part, making
            )
        self._check_expression(window.operation, making)

    def _add_windows(self, windows: Mapping[str, WindowExpr]) -> None:
        """One `$setWindowFields` for each partition and order in use."""
        stages: dict[Any, dict[str, Any]] = {}
        for name, window in windows.items():
            stage = stages.get(window.group)
            if stage is None:
                stage = {}
                named = [
                    p
                    if isinstance(p, tuple)
                    else (str(p).rsplit(".", 1)[-1], p)
                    for p in window.partition_by
                ]
                if len(named) == 1:
                    stage["partitionBy"] = ref(named[0][1])
                elif named:
                    stage["partitionBy"] = {
                        name: ref(path) for name, path in named
                    }
                if window.sort:
                    stage["sortBy"] = window.sort
                stage["output"] = {}
                stages[window.group] = stage
            stage["output"][name] = window.operation
        self._stages.extend(
            {"$setWindowFields": stage} for stage in stages.values()
        )

    @_step
    def group_by(
        self, *fields: FieldRef, **named: FieldRef
    ) -> "FrameGroupBy[Self]":
        """
        Start a `$group` stage - call `.agg(...)` to complete it.

        A key given as a field is named by the last segment of its path
        (`Order.items.sku` gives the column `sku`). A key given as a keyword
        takes that name (`group_by(item=Order.items.sku)`). Two keys that
        would get the same name are refused: name one of them.
        """
        return self._group_by(*fields, **named)

    def _group_by(
        self, *fields: FieldRef, **named: FieldRef
    ) -> "FrameGroupBy[Self]":
        """`group_by` on this Frame itself, for the steps that build on it."""
        self._flush_filters()
        for f in fields:
            if isinstance(f, AggExpr):
                raise QueryError(
                    "a key that is an expression needs a name, for example "
                    "group_by(year=agg.Year(Order.placed))",
                    hint="Name the key, for example group_by(year=agg.Year(Order.placed)).",
                )
        keys = [
            (str(self._column_name(f)).rsplit(".", 1)[-1], str(f))
            for f in fields
        ]
        for f in named.values():
            if isinstance(f, AggExpr):
                self._check_expression(f.expr)
        keys.extend(
            (
                name,
                f.expr
                if isinstance(f, AggExpr)
                else str(self._column_name(f)),
            )
            for name, f in named.items()
        )
        names = [name for name, _ in keys]
        for name in names:
            if names.count(name) > 1:
                raise QueryError(
                    f"two keys would be named '{name}'; name one of them, "
                    f"for example group_by({name}_2=...)",
                    hint=f"Name one of the keys differently, for example group_by({name}_2=...).",
                )
        return FrameGroupBy(self, keys)

    def _open_run(self) -> Keys | None:
        """The keys of the last run of `sort()` calls, or None when the last
        step of the Frame is not that sort (a filter that waits to be added
        is a step too)."""
        if (
            self._sort_stage is not None
            and not self._pending_filters
            and self._stages
            and self._stages[-1] is self._sort_stage
        ):
            return self._sort_keys
        return None

    @_step
    def sort(self, *args: SortArg, merge: bool = False) -> Self:
        """
        Order the rows. Calls that follow each other, with no other step
        between them, are one sort: their keys go into one list, a field may
        be named once, and the order is the order of the keys. The sort of a
        find query this Frame came from is the first call. Any other step
        between two calls makes the next call a new sort.

        A key is a field name, `"+name"`, `"-name"`, a model field, a pair
        `(name, 1 or -1)` or a list of these. A name must be a field as the
        database stores it, or a column of an earlier step.

        `merge=True` puts the keys at the end of the last sort and drops the
        earlier mention of the same field. `clear_sort()` removes the last
        sort. A field named twice is `QueryError` and the Frame stays as it
        was.
        """
        keys = read_keys(args)
        run = self._open_run()
        combined = combine(run or [], keys, merge)
        if run is not None:
            self._stages.pop()
        for name, _ in keys:
            self._column_name(name)
        self._flush_filters()
        stage: dict[str, Any] = {
            "$sort": {name: int(way) for name, way in combined}
        }
        self._stages.append(stage)
        self._sort_stage = stage
        self._sort_keys = combined
        return self

    @_step
    def clear_sort(self) -> Self:
        """
        Remove the last sort: the calls of `sort()` that follow each other
        at the end of the Frame, with the sort of the find query when it is
        part of them. When the last step is not a sort nothing changes.
        """
        if self._open_run() is not None:
            self._stages.pop()
            self._sort_stage = None
            self._sort_keys = []
        return self

    @_step
    def limit(self, n: int) -> Self:
        """Add a `$limit` stage. `n` is a whole number of 1 or more."""
        _whole("limit", n, 1)
        self._flush_filters()
        self._stages.append({"$limit": n})
        return self

    head = limit
    """Alias for `.limit()` (Polars naming)."""

    # Stages that keep the order of the rows, so a sort before them still
    # decides the order of what they give.
    _KEEP_ORDER = (
        "$match",
        "$project",
        "$set",
        "$addFields",
        "$unset",
        "$skip",
        "$limit",
        "$lookup",
        "$unwind",
    )

    @_step
    def tail(self, n: int) -> Self:
        """
        The last `n` rows of the sorted result, in the order of the sort
        (`tail` of Polars). The database has no order without a `sort`, so
        the pipeline needs one, and no step after it may lose the order
        (`group_by`, `unique`, `concat`, `sample`, a window column, a raw
        stage): sort again after such a step. It is the sort turned over, a
        `$limit`, and the sort again.
        """
        _whole("tail", n, 1)
        self._flush_filters()
        spec: dict[str, int] | None = None
        for stage in reversed(self._stages):
            (name,) = stage
            if name == "$sort":
                spec = stage["$sort"]
                break
            if name not in self._KEEP_ORDER:
                break
        if spec is None:
            raise QueryError(
                "tail needs a sort that decides the order: add sort(...) "
                "before it, and after a step that loses the order "
                "(group_by, unique, concat, sample, a window column)",
                hint="Add sort(...) before tail, and after a step that loses the order (group_by, unique, concat, sample, a window column).",
            )
        if any(v not in (1, -1) for v in spec.values()):
            raise QueryError(
                "tail cannot turn this sort over (a sort by a value such as "
                "$meta has no direction): sort again by a field before tail",
                hint="Sort by a field before tail; a sort by a value such as $meta has no direction to turn over.",
            )
        self._stages.append({"$sort": {k: -v for k, v in spec.items()}})
        self._stages.append({"$limit": n})
        self._stages.append({"$sort": dict(spec)})
        return self

    @_step
    def skip(self, n: int) -> Self:
        """Add a `$skip` stage. `n` is a whole number of 0 or more."""
        _whole("skip", n, 0)
        self._flush_filters()
        self._stages.append({"$skip": n})
        return self

    @_step
    def count(self, name: str = "count") -> Self:
        """
        Replace the rows with one row holding their number. With no rows the
        row is `{name: 0}`, as in pandas and Polars (needs MongoDB 6.0).

        Inside a `facet` branch it is a plain `$count` and no rows give an
        empty list: MongoDB refuses `$unionWith` and a nested `$facet` there.
        """
        if not isinstance(name, str):
            raise QueryError(
                f"count() names its column with text, got {type(name).__name__}",
                hint="Write a name, for example count('orders'); with no argument the column is 'count'.",
            )
        self._flush_filters()
        self._reset_columns([name])
        if self._in_facet:
            self._stages.append({"$count": name})
            return self
        self._stages.append({"$group": {"_id": None, name: {"$sum": 1}}})
        # $group of no rows gives no row, so a row with 0 is added and summed
        self._stages.append(
            {
                "$unionWith": {
                    "pipeline": [{"$documents": [{"_id": None, name: 0}]}]
                }
            }
        )
        self._stages.append(
            {"$group": {"_id": None, name: {"$sum": f"${name}"}}}
        )
        self._stages.append({"$project": {"_id": 0}})
        return self

    @_step
    def sample(self, n: int) -> Self:
        """
        A random sample of `n` rows - `$sample` (`n` is a whole number of 1
        or more). The answer is inexact.
        """
        _whole("sample", n, 1)
        self._flush_filters()
        self._stages.append({"$sample": {"size": n}})
        return self

    @_step
    def top(
        self,
        *fields: FieldRef,
        n: int = 10,
        as_: str = "count",
        **named: FieldRef,
    ) -> Self:
        """
        The `n` most common values of the given fields, with how often each
        occurs. Keys are named as in `group_by`. Ties are ordered by the
        keys, so the answer does not change between runs.
        """
        _whole("top", n, 1)
        self._column_name(as_, existing=False)
        group = self._group_by(*fields, **named)
        keys = group._keys
        if not keys:
            raise QueryError(
                "top needs at least one field",
                hint="Name at least one field, for example top('country', n=5).",
            )
        group._apply(self, {as_: Count()})
        order: dict[str, int] = {as_: -1}
        order.update({name: 1 for name, _ in keys})
        self._stages.append({"$sort": order})
        self._stages.append({"$limit": n})
        return self

    @_step
    def time_bucket(
        self,
        field: FieldRef,
        unit: str,
        *,
        every: int | None = None,
        as_: str = "bucket",
        timezone: str = "UTC",
        by: FieldRef | Sequence[FieldRef] = (),
    ) -> "FrameGroupBy[Self]":
        """
        Group by a date cut to `unit` (`$dateTrunc`), then call `.agg(...)`
        (no accumulators means a count). The result is sorted by the bucket.
        `by` adds more keys, named as in `group_by`.
        """
        _check_unit(unit)
        self._column_name(as_, existing=False)
        if not isinstance(timezone, str) or timezone.startswith("$"):
            raise QueryError(
                f"timezone must be a timezone name without a leading '$', got {timezone!r}",
                hint="Pass a timezone name such as 'UTC' or 'America/New_York'.",
            )
        if every is not None:
            _whole("every", every, 1)
        self._flush_filters()
        truncate: dict[str, Any] = {
            "date": ref(self._column_name(field)),
            "unit": unit,
            "timezone": timezone,
        }
        if every is not None:
            truncate["binSize"] = every
        keys: list[tuple[str, Any]] = [(as_, {"$dateTrunc": truncate})]
        keys.extend(self._group_by(*_as_fields(by))._keys)
        names = [name for name, _ in keys]
        if names.count(as_) > 1:
            raise QueryError(
                f"two keys would be named '{as_}'; name one of them, for "
                f"example time_bucket(..., as_='{as_}_2') or group_by"
                f"({as_}_2=...)",
                hint=f"Give the bucket another name, for example time_bucket(..., as_='{as_}_2').",
            )
        return FrameGroupBy(self, keys, default_count=True, order={as_: 1})

    @_step
    def bucket(
        self,
        field: FieldRef,
        *,
        boundaries: list[Any] | None = None,
        auto: int | None = None,
        default: Any = None,
    ) -> "FrameBucketBy[Self]":
        """
        Group by ranges of a field, then call `.agg(...)` (no accumulators
        means a count). Give `boundaries` for fixed ranges (`$bucket`, the
        column is `bucket`) or `auto` for that many ranges of about equal size
        (`$bucketAuto`, the columns are `bucket_min` and `bucket_max`).
        """
        if boundaries is not None and auto is not None:
            raise QueryError(
                "bucket takes boundaries or auto, not both: boundaries "
                "for fixed ranges, auto for ranges of about equal size",
                hint="Give boundaries for fixed ranges, or auto for ranges of about equal size, not both.",
            )
        if auto is not None:
            _whole("auto", auto, 1)
            if default is not None:
                raise QueryError(
                    "default is for boundaries (the rows outside the ranges); "
                    "auto puts every row in a range, so it has no default",
                    hint="Remove default, or give boundaries; auto puts every row in a range.",
                )
        self._flush_filters()
        stage: dict[str, Any] = {"groupBy": ref(self._column_name(field))}
        if boundaries is not None:
            stage["boundaries"] = boundaries
            if default is not None:
                stage["default"] = default
        elif auto is not None:
            stage["buckets"] = auto
        else:
            raise QueryError(
                "bucket needs boundaries or auto",
                hint="Pass boundaries=[...] for fixed ranges, or auto=5 for about equal ranges.",
            )
        return FrameBucketBy(self, stage, auto=boundaries is None)

    @_step
    def pivot(
        self,
        *,
        index: FieldRef,
        on: FieldRef,
        value: Accumulator | None = None,
    ) -> Self:
        """
        A table with one row for each value of `index` and one column for
        each value of `on`, as `DataFrame.pivot` of Polars. `value` says what
        goes into a cell (`agg.Sum(Order.amount)`); the default is a count.
        Many distinct values of `on` make very wide rows.

        The values of `on` become column names, so two of them must not give
        one name: a value that equals the name of the index column, a missing
        value and the text `(none)`, or `1` and `"1"`. As in Polars that is an
        error (`QueryError`, raised when the rows are read), never a silent
        merge. A missing value and null count as two values too.
        """
        if value is not None:
            _check_accumulators({"value": value}, "{name}")
        row, column = str(index).rsplit(".", 1)[-1], str(on).rsplit(".", 1)[-1]
        if row == column:
            raise QueryError(
                "index and on must be different fields",
                hint="Use two different fields: index is the row key, on is the column to spread.",
            )
        self._group_by(index, on)._apply(
            self, {"value": Count() if value is None else value}
        )
        self._reset_columns(None)
        self._stages.extend(pivot_tail(row, column))
        self._stages.append({"$sort": {row: 1}})
        return self

    @_step
    def facet(self, **branches: Callable[[Any], Any]) -> Self:
        """
        Several summaries of the same rows in one pass. Each keyword is a
        function that gets an empty `Frame` of the same model and returns it
        with steps added: `facet(total=lambda f: f.count("n"))`. The result
        is one row with a list of rows under each name.
        """
        if not branches:
            raise QueryError(
                "facet needs at least one branch",
                hint="Add at least one branch, for example facet(total=lambda f: f.count('n')).",
            )
        self._flush_filters()
        built: dict[str, list[dict[str, Any]]] = {}
        for name, build in branches.items():
            branch = self._branch()
            branch._in_facet = True
            result = _check_branch(name, build)(branch)
            _check_built(name, result)
            built[name] = result.get_aggregation_pipeline()
        self._stages.append({"$facet": built})
        self._reset_columns(built)
        return self

    @_step
    def explode(
        self,
        field: FieldRef,
        *,
        keep_empty: bool = False,
        index: str | None = None,
    ) -> Self:
        """
        Unwind an array field into one row per element - `$unwind`. With
        `keep_empty` a row whose array is empty or missing stays; `index` names
        a column that gets the position of the element.
        """
        if index is not None:
            self._column_name(index, existing=False)
        if index == "":
            raise QueryError(
                "index of explode must be a column name, not an empty text",
                hint="Give index a column name, for example explode('tags', index='pos'), or leave index out.",
            )
        self._flush_filters()
        self._column_name(field)
        if index:
            self._add_column(index)
        if not keep_empty and index is None:
            self._stages.append({"$unwind": ref(field)})
            return self
        stage: dict[str, Any] = {
            "path": ref(field),
            "preserveNullAndEmptyArrays": keep_empty,
        }
        if index:
            stage["includeArrayIndex"] = index
        self._stages.append({"$unwind": stage})
        return self

    @_step
    def drop(self, *fields: FieldRef) -> Self:
        """Remove fields - `$unset`."""
        if not fields:
            raise QueryError(
                "drop needs at least one field",
                hint="Name the fields to drop, for example drop('internal_note').",
            )
        self._flush_filters()
        gone = [str(self._column_name(f)) for f in fields]
        for name in gone:
            self._drop_column(name)
        self._stages.append({"$unset": gone})
        return self

    @_step
    def lookup(
        self,
        other: Any,
        *,
        left_on: FieldRef,
        right_on: FieldRef = "_id",
        as_: str | None = None,
        with_deleted: bool = False,
    ) -> Self:
        """
        Raw `$lookup` - the joined documents land as an array field, same
        as Mongo does natively. Use `.join()` instead for a flat,
        dataframe-style join. `as_` defaults to the joined model's class
        name, lowercased. A model with soft delete adds only the rows that
        are not marked deleted, as `find()` and a link do; `with_deleted=True`
        adds the marked rows too. A model that is a child of a class family
        adds the rows of its class and its children only.
        """
        if as_ is not None:
            self._column_name(as_, existing=False)
        return self._join_with(
            self._lookup_spec(other, left_on, right_on, with_deleted),
            as_ or self._label_of(other),
            many=True,
        )

    def _lookup_spec(
        self,
        other: Any,
        left_on: FieldRef,
        right_on: FieldRef,
        with_deleted: bool,
    ) -> dict[str, Any]:
        """The `$lookup` of a join or a lookup, without the `as`."""
        self._bring(other)
        spec: dict[str, Any] = {
            "from": self._collection_of(other),
            "localField": str(self._column_name(left_on)),
            "foreignField": self._column_name(right_on, existing=False),
        }
        hidden = self._hide_deleted_of(other, with_deleted)
        if hidden:
            spec["pipeline"] = hidden
        return spec

    def _join_with(
        self,
        lookup: dict[str, Any],
        as_field: str,
        *,
        many: bool,
        keep_unmatched: bool = False,
    ) -> Self:
        """`$lookup` with a ready spec, then `$unwind` unless `many`."""
        if self._columns is not None and as_field in self._columns:
            raise QueryError(
                f"as_={as_field!r} would replace the column {as_field!r}; "
                "give the joined documents another name with as_",
                hint="Choose another name for the joined documents with as_, for example as_='customer_doc'.",
            )
        self._flush_filters()
        self._add_column(as_field)
        self._stages.append({"$lookup": {**lookup, "as": as_field}})
        if not many:
            self._stages.append(
                {
                    "$unwind": {
                        "path": f"${as_field}",
                        "preserveNullAndEmptyArrays": keep_unmatched,
                    }
                }
            )
        return self

    @_step
    def join(
        self,
        other: Any,
        *,
        left_on: FieldRef,
        right_on: FieldRef = "_id",
        how: str = "inner",
        as_: str | None = None,
        with_deleted: bool = False,
    ) -> Self:
        """
        Dataframe-style join - `$lookup` immediately followed by `$unwind`
        on the joined array, so each row has one match, not Mongo's list of
        matches. The matching document is a nested object under `as_` (the
        class name in lower case by default): read it as `"supplier.name"`,
        or lift fields to the top with
        `select(supplier_name=agg.Col("supplier.name"))`.
        `how="inner"` (default) drops rows with no match; `how="left"` keeps
        them with the joined field absent. Any other `how` raises
        `QueryError`. A model with soft delete adds only the rows that are
        not marked deleted, as `find()` and a link do; `with_deleted=True`
        adds the marked rows too. A model that is a child of a class family
        adds the rows of its class and its children only.
        """
        if how not in ("inner", "left"):
            raise QueryError(
                f"how must be 'inner' or 'left', got {how!r}",
                hint="Use how='inner' or how='left'.",
            )
        if as_ is not None:
            self._column_name(as_, existing=False)
        return self._join_with(
            self._lookup_spec(other, left_on, right_on, with_deleted),
            as_ or self._label_of(other),
            many=False,
            keep_unmatched=how == "left",
        )

    # ----------------------------------------------------- small verbs

    @_step
    def rename(self, **names: str) -> Self:
        """
        Rename fields: `rename(price="amount")` (the old name is the keyword,
        as in the dictionary of Polars). Two names can be swapped.
        """
        if not names:
            raise QueryError(
                "rename needs at least one name",
                hint="Give the old name as the keyword and the new name as the value, for example rename(price='amount').",
            )
        moves: dict[str, str] = {}
        for old, new in names.items():
            self._column_name(old)
            if not isinstance(new, str) or not new or new.startswith("$"):
                raise QueryError(
                    f"the new name of '{old}' must be a plain text, got "
                    f"{new!r}",
                    hint="Give the new name as text, for example rename(price='amount').",
                )
            if old != new:
                moves[old] = new
        targets = list(moves.values())
        for new in targets:
            if targets.count(new) > 1:
                raise QueryError(
                    f"two fields would be named '{new}'",
                    hint="Give each field its own new name.",
                )
        if not moves:
            return self
        self._flush_filters()
        self._stages.append(
            {"$set": {new: f"${old}" for old, new in moves.items()}}
        )
        gone = [old for old in moves if old not in targets]
        for old in gone:
            self._drop_column(old)
        for new in targets:
            self._add_column(new)
        if gone:
            self._stages.append({"$unset": gone})
        return self

    @_step
    def unique(self, *fields: FieldRef, keep: KeepRow = "first") -> Self:
        """
        One row for each different combination of the fields, with the whole
        row kept (`$group` and `$replaceWith`); without fields, whole
        documents are compared. `keep` says which row of a group stays: the
        `first` or the `last` of the current order. The order of the result
        is not defined, and the rows of one group are held in memory while it
        runs.
        """
        if not isinstance(keep, str) or keep not in get_args(KeepRow):
            raise QueryError(
                f"keep is 'first' or 'last', got {keep!r}",
                hint="Use keep='first' or keep='last'.",
            )
        key: Any = "$$ROOT"
        if fields:
            key = {
                name: ref(path) for name, path in self._group_by(*fields)._keys
            }
        else:
            self._flush_filters()
        self._stages.append(
            {"$group": {"_id": key, "row": {f"${keep}": "$$ROOT"}}}
        )
        self._stages.append({"$replaceWith": "$row"})
        return self

    distinct = unique
    """Another name of `.unique()`."""

    @_step
    def drop_nulls(self, *fields: FieldRef) -> Self:
        """
        Keep the rows that have a value in every given field (not null, not
        missing).
        """
        if not fields:
            raise QueryError(
                "drop_nulls needs at least one field",
                hint="Name the fields to check, for example drop_nulls('email').",
            )
        return self.filter(
            *[{str(self._column_name(f)): {"$ne": None}} for f in fields]
        )

    @_step
    def fill_null(self, **values: Any) -> Self:
        """
        Put a value where a field is null or missing:
        `fill_null(coupon="none")`. Text is text, a model field is read as
        that field.
        """
        if not values:
            raise QueryError(
                "fill_null needs at least one field",
                hint="Name the fields to fill, for example fill_null(coupon='none').",
            )
        self._flush_filters()
        for name in values:
            self._column_name(name)
        filled = {name: self._value(value) for name, value in values.items()}
        _refuse_window_left(filled)
        self._stages.append(
            {
                "$set": {
                    name: {"$ifNull": [f"${name}", value]}
                    for name, value in filled.items()
                }
            }
        )
        return self

    @_step
    def forward_fill(
        self,
        *fields: FieldRef,
        sort: SortArg,
        partition_by: FieldRef | Sequence[FieldRef] | None = None,
    ) -> Self:
        """
        Put the last known value where a field is null or missing, in the
        order of `sort` (a field, `"-field"` or a list of them), for each
        value of `partition_by` when it is given - `$fill` with `locf`:
        `forward_fill("price", sort="day", partition_by="ticker")`.
        A gap with nothing before it stays null.
        """
        return self._fill("forward_fill", fields, sort, partition_by, 1)

    @_step
    def backward_fill(
        self,
        *fields: FieldRef,
        sort: SortArg,
        partition_by: FieldRef | Sequence[FieldRef] | None = None,
    ) -> Self:
        """
        Put the next known value where a field is null or missing, in the
        order of `sort`, for each value of `partition_by` when it is given.
        The same as `forward_fill` read from the other end. A gap with
        nothing after it stays null.
        """
        return self._fill("backward_fill", fields, sort, partition_by, -1)

    def _fill(
        self,
        verb: str,
        fields: Sequence[FieldRef],
        sort: SortArg,
        partition_by: FieldRef | Sequence[FieldRef] | None,
        direction: int,
    ) -> Self:
        if not fields:
            raise QueryError(
                f"{verb} needs at least one field",
                hint=f"Name at least one field for {verb}.",
            )
        spec = sort_spec(sort)
        if not spec:
            raise QueryError(
                f"{verb} needs a sort, for example sort='day'",
                hint=f"Give {verb} a sort, for example sort='day'.",
            )
        self._flush_filters()
        stage: dict[str, Any] = {
            "sortBy": {
                str(self._column_name(name)): way * direction
                for name, way in spec.items()
            }
        }
        if partition_by is not None:
            parts = _as_fields(partition_by)
            stage["partitionByFields"] = [
                str(self._column_name(p)) for p in parts
            ]
        stage["output"] = {
            str(self._column_name(f)): {"method": "locf"} for f in fields
        }
        self._stages.append({"$fill": stage})
        return self

    @_step
    def densify(
        self,
        field: FieldRef,
        *,
        step: float,
        unit: str | None = None,
        partition_by: FieldRef | Sequence[FieldRef] | None = None,
        bounds: DensifyBounds | tuple[Any, Any] | list[Any] | None = None,
    ) -> Self:
        """
        Add the rows a series lacks - `$densify`: a row for every `step`
        between the values of `field`, a number or a date (a date needs a
        `unit`: `"day"`, `"week"`, `"month"` and so on).
        `densify("day", step=1, partition_by="ticker")`. The new rows hold
        the key fields only, every other field is missing, so follow with
        `forward_fill` to carry values over.

        `bounds` says where a series starts and ends: `"partition"` its own
        first and last value (the default when `partition_by` is given),
        `"full"` the first and last value of all rows (the default without
        `partition_by`), or `(low, high)`.
        """
        if (
            isinstance(step, bool)
            or not isinstance(step, int | float)
            or step <= 0
        ):
            raise QueryError(
                f"step must be a number above 0, got {step!r}",
                hint="Give a step above 0, for example `step=1`.",
            )
        if unit is not None:
            _check_unit(unit)
        name = str(self._column_name(field))
        kind = self._field_kind(name)
        if kind == "date" and unit is None:
            raise QueryError(
                f"{name!r} is a date field, densify needs a unit",
                hint=f"Give unit='day' (or another unit): densify({name!r}, step={step!r}, unit='day').",
            )
        if kind == "number" and unit is not None:
            raise QueryError(
                f"{name!r} is a number field, a unit is only for dates",
                hint=f"Leave unit out: densify({name!r}, step={step!r}).",
            )
        if bounds is None:
            bounds = "full" if partition_by is None else "partition"
        if bounds == "partition" and partition_by is None:
            raise QueryError(
                "bounds='partition' needs partition_by, or use bounds='full'",
                hint="Add partition_by to partition the window, or use bounds='full' for the whole table.",
            )
        if isinstance(bounds, str):
            if bounds not in get_args(DensifyBounds):
                raise QueryError(
                    "bounds is 'full', 'partition' or (low, high), got "
                    f"{bounds!r}",
                    hint="Use bounds='full', bounds='partition' or a pair (low, high).",
                )
            limits: Any = bounds
        elif isinstance(bounds, list | tuple) and len(bounds) == 2:
            limits = list(bounds)
        else:
            raise QueryError(
                f"bounds is 'full', 'partition' or (low, high), got {bounds!r}",
                hint="Use bounds='full', bounds='partition' or a pair (low, high).",
            )
        self._flush_filters()
        stage: dict[str, Any] = {"field": name}
        if partition_by is not None:
            parts = _as_fields(partition_by)
            stage["partitionByFields"] = [
                str(self._column_name(p)) for p in parts
            ]
        span: dict[str, Any] = {"step": step}
        if unit is not None:
            span["unit"] = unit
        span["bounds"] = limits
        stage["range"] = span
        self._stages.append({"$densify": stage})
        return self

    @_step
    def concat(self, other: Any, *, with_deleted: bool = False) -> Self:
        """
        Add the rows of another model, of a collection by name, or of another
        Frame with its own steps - `$unionWith`. The order of the rows is not
        defined. A model with soft delete adds only the rows that are not
        marked deleted; `with_deleted=True` adds the marked rows too. A model
        that is a child of a class family adds the rows of its class and its
        children only. A collection by name is not filtered, and a Frame
        brings its own filters.
        """
        self._flush_filters()
        self._reset_columns(None)
        steps: list[dict[str, Any]] = []
        if with_deleted and isinstance(other, PipelineBuilder):
            raise QueryError(
                "with_deleted is for a model; a Frame brings its own "
                "filters, so state them on that Frame",
                hint="Put the condition on that Frame itself; with_deleted is for a model that is passed directly.",
            )
        if with_deleted and not hasattr(other, "beanie_model"):
            self._hide_deleted_of(other, with_deleted)  # refuses
        self._bring(other)
        if isinstance(other, PipelineBuilder):
            collection = other._own_collection()
            steps = other.get_aggregation_pipeline()
        elif isinstance(other, str):
            collection = str(other)
        elif hasattr(other, "beanie_model"):
            collection = self._collection_of(other)
            steps = self._hide_deleted_of(other, with_deleted)
        else:
            raise QueryError(
                "concat takes a model, a collection name or a Frame, got "
                f"{type(other).__name__}",
                hint="Pass a model class, the name of a collection as text, or a Frame.",
            )
        self._stages.append(
            {"$unionWith": {"coll": collection, "pipeline": steps}}
            if steps
            else {"$unionWith": collection}
        )
        return self

    union = concat
    """Another name of `.concat()`."""

    @_step
    def unpivot(
        self,
        on: Sequence[FieldRef],
        index: Sequence[FieldRef] = (),
        variable_name: str = "variable",
        value_name: str = "value",
    ) -> Self:
        """
        One row for each field of `on` and each row: the field name goes to
        `variable_name` and its value to `value_name`; the fields of `index`
        stay. Everything else, `_id` included, is dropped. A row that lacks a
        field of `on` has no `value_name` in its line.
        """
        self._column_name(variable_name, existing=False)
        self._column_name(value_name, existing=False)
        on = _as_fields(on)
        index = _as_fields(index)
        if not on:
            raise QueryError(
                "unpivot needs at least one field in on",
                hint="Name the columns to turn into rows, for example unpivot(on=['q1', 'q2'], index=['id']).",
            )
        if variable_name == value_name:
            raise QueryError(
                "variable_name and value_name must differ",
                hint="Give the two output columns different names, for example variable_name='quarter', value_name='sales'.",
            )
        for field in on:
            self._column_name(field)
        kept = [str(self._column_name(i)) for i in index]
        for name in (variable_name, value_name):
            if name in kept:
                raise QueryError(
                    f"'{name}' is also a field of index",
                    hint="Rename the column that is in index, or choose another variable_name or value_name.",
                )
        self._flush_filters()
        self._reset_columns(
            [*(name.split(".")[0] for name in kept), variable_name, value_name]
        )
        self._stages.append(
            {
                "$set": {
                    "_unpivot": [
                        {variable_name: str(f), value_name: ref(f)} for f in on
                    ]
                }
            }
        )
        self._stages.append({"$unwind": "$_unpivot"})
        project: dict[str, Any] = {"_id": 0}
        project.update({name: 1 for name in kept})
        project[variable_name] = f"$_unpivot.{variable_name}"
        project[value_name] = f"$_unpivot.{value_name}"
        self._stages.append({"$project": project})
        return self

    @_step
    def describe(self, *fields: FieldRef, median: bool = False) -> Self:
        """
        One row for each field with `count` (values that are not null),
        `null_count`, `mean`, `std`, `min` and `max` (`mean` and `std` are null
        for a field that is not a number). With `median=True` a `median`
        column is added between `min` and `max`: it is approximate and needs
        MongoDB 7.0, so it is off by default and describe works on 6.0.
        """
        if not fields:
            raise QueryError(
                "describe needs at least one field",
                hint="Name the fields to describe, for example describe('price', 'qty').",
            )
        self._flush_filters()
        for field in fields:
            self._column_name(field)
        self._reset_columns(
            ["column", "count", "null_count", "mean", "std", "min"]
            + (["median"] if median else [])
            + ["max"]
        )
        group: dict[str, Any] = {"_id": None}
        rows: list[dict[str, Any]] = []
        for index, field in enumerate(fields):
            path = ref(field)
            prefix = f"c{index}_"
            has = {"$gt": [path, None]}
            group[prefix + "count"] = {"$sum": {"$cond": [has, 1, 0]}}
            group[prefix + "nulls"] = {"$sum": {"$cond": [has, 0, 1]}}
            group[prefix + "mean"] = {"$avg": path}
            group[prefix + "std"] = {"$stdDevSamp": path}
            group[prefix + "min"] = {"$min": path}
            row: dict[str, Any] = {
                "column": str(field),
                "count": f"${prefix}count",
                "null_count": f"${prefix}nulls",
                "mean": f"${prefix}mean",
                "std": f"${prefix}std",
                "min": f"${prefix}min",
            }
            if median:
                group[prefix + "median"] = {
                    "$median": {"input": path, "method": "approximate"}
                }
                row["median"] = f"${prefix}median"
            group[prefix + "max"] = {"$max": path}
            row["max"] = f"${prefix}max"
            rows.append(row)
        self._stages.append({"$group": group})
        self._stages.append({"$project": {"_id": 0, "rows": rows}})
        self._stages.append({"$unwind": "$rows"})
        self._stages.append({"$replaceWith": "$rows"})
        return self

    @_step
    def raw_stage(self, stage: dict[str, Any]) -> Self:
        """
        Escape hatch: append a bare pipeline stage dict as-is. A Frame reads
        data, so a stage that writes it (`$out`, `$merge`) or runs JavaScript
        (`$function`, `$accumulator`, `$where`), at any depth, raises
        `QueryError`. Use `aggregate()` for those.
        """
        _check_stage(stage)
        refuse_pipeline_writes_and_javascript(stage, where="raw_stage")
        self._flush_filters()
        self._reset_columns(None)
        self._stages.append(copied(stage))
        return self

    def get_aggregation_pipeline(self) -> list[dict[str, Any]]:
        """The stages. Reading does not change the Frame."""
        work = self._evolve()
        work._flush_filters()
        _refuse_window_left(work._stages)
        refuse_pipeline_writes_and_javascript(work._stages)
        return copied(work._stages)
