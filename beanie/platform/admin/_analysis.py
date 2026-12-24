"""
The analysis page: steps a person puts together become a Frame.

A step is written as short text in the address (`filter|status|is|paid`), so a
analysis can be bookmarked and shared. The text is read into a small closed set
of steps (filter, join, group, sort, limit), every field name is checked against
the schema, and only then a `Frame` is built from the result. Nothing the
person types is ever run as code or put into a pipeline as it is, and the
pipeline still goes through the data service, which applies the person's
limits and denied collections.

The same steps also give the Python that makes the same Frame, so the page
doubles as a way to learn the API.
"""

from __future__ import annotations

import datetime as dt
import pprint
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, cast

from beanie._odm.queries.frame import Frame
from beanie.agg import Accumulator, Avg, Count, First, Last, Max, Min, Sum
from beanie.exceptions import (
    FilterError,
    ModelAdminError,
    QueryError,
)
from beanie.exceptions._admin import AnalysisError
from beanie.platform.admin._browse import (
    OPS,
    build_filter,
    find_field,
    parse_condition,
)
from beanie.platform.admin._models import ModelView, field_at, id_types
from beanie.platform.introspection._ir import ObjectType

MAX_STEPS = 12
MAX_ROWS = 1000
KINDS = ("filter", "join", "group", "sort", "limit")
FUNCTIONS = ("count", "sum", "avg", "min", "max", "first", "last")
JOINS = ("left", "inner")
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,40}")
_IDENT = re.compile(r"[A-Za-z][A-Za-z0-9_]*")
_ACCUMULATORS: dict[str, type[Any]] = {
    "sum": Sum,
    "avg": Avg,
    "min": Min,
    "max": Max,
    "first": First,
    "last": Last,
}


_COMPARISONS = {
    "$ne": "!=",
    "$gt": ">",
    "$gte": ">=",
    "$lt": "<",
    "$lte": "<=",
}


@dataclass(frozen=True)
class Step:
    kind: str
    args: tuple[str, ...]

    def text(self) -> str:
        return "|".join((self.kind, *self.args))

    def label(self) -> str:
        a = list(self.args)
        if self.kind == "filter":
            tail = f" {a[2]}" if len(a) > 2 and a[2] else ""
            return f"filter {a[0]} {OPS.get(a[1], a[1])}{tail}"
        if self.kind == "join":
            return f"join {a[0]} on {a[1]} = {a[2]} ({a[3]})"
        if self.kind == "group":
            return f"group by {a[0]}: {a[1]}"
        if self.kind == "sort":
            return f"sort by {a[0]} {'down' if a[1] == 'desc' else 'up'}"
        return f"limit {a[0]}"

    def card(self) -> tuple[str, str]:
        """A title and a line of detail, for the card of the step."""
        a = list(self.args)
        if self.kind == "filter":
            tail = f" {a[2]}" if len(a) > 2 and a[2] else ""
            return "Filter", f"{a[0]} {OPS.get(a[1], a[1])}{tail}"
        if self.kind == "join":
            keep = "keep all rows" if a[3] == "left" else "keep matches"
            return "Join", f"{a[0]} on {a[1]} = {a[2]}, {keep}"
        if self.kind == "group":
            return "Group", f"by {a[0]}: {a[1]}"
        if self.kind == "sort":
            return "Sort", f"{'-' if a[1] == 'desc' else ''}{a[0]}"
        return "Limit", f"{a[0]} rows"


def parse_steps(texts: Sequence[str], max_rows: int = MAX_ROWS) -> list[Step]:
    """Read the steps of an address. Raises `AnalysisError` for a bad one."""
    if len(texts) > MAX_STEPS:
        raise AnalysisError(
            f"an analysis has at most {MAX_STEPS} steps",
            hint="Split the analysis into two, or remove a step.",
        )
    return [parse_step(text, max_rows) for text in texts]


def parse_step(text: str, max_rows: int = MAX_ROWS) -> Step:
    kind, _, rest = text.partition("|")
    kind = kind.strip().lower()
    if kind not in KINDS:
        raise AnalysisError(
            f"unknown step {kind!r}; use one of: {', '.join(KINDS)}",
            hint=f"Start the step with one of: {', '.join(KINDS)}.",
        )
    if kind == "filter":
        try:
            found = parse_condition(rest)
        except FilterError as error:
            raise AnalysisError(
                str(error),
                hint=error.beanie_hint
                or "Write the filter as field|operator|value.",
            ) from error
        return Step(kind, (found.field, found.op, found.value))
    parts = rest.split("|")
    if kind == "join":
        if len(parts) < 2 or not parts[0].strip() or not parts[1].strip():
            raise AnalysisError(
                "a join needs a collection and a field",
                hint="Choose the collection and the fields in the Join form under "
                "Add a step.",
            )
        how = (
            parts[3].strip() if len(parts) > 3 and parts[3].strip() else "left"
        )
        if how not in JOINS:
            raise AnalysisError(
                f"a join is one of: {', '.join(JOINS)}",
                hint=f"Write the join kind as one of: {', '.join(JOINS)}.",
            )
        right = (
            parts[2].strip() if len(parts) > 2 and parts[2].strip() else "_id"
        )
        return Step(kind, (parts[0].strip(), parts[1].strip(), right, how))
    if kind == "group":
        by = ",".join(p.strip() for p in parts[0].split(",") if p.strip())
        if len(parts) < 2 or not by:
            raise AnalysisError(
                "a group needs the fields to group by",
                hint="Name at least one field to group by.",
            )
        aggregations = parse_aggregations(parts[1])
        return Step(
            kind,
            (
                by,
                ",".join(
                    f"{n}={f}:{p}" if p else f"{n}={f}"
                    for n, f, p in aggregations
                ),
            ),
        )
    if kind == "sort":
        field_name = parts[0].strip()
        direction = (
            parts[1].strip() if len(parts) > 1 and parts[1].strip() else "asc"
        )
        if not field_name or direction not in ("asc", "desc"):
            raise AnalysisError(
                "a sort needs a field and asc or desc",
                hint="Give a field and the direction, for example `sort|price|desc`.",
            )
        return Step(kind, (field_name, direction))
    try:
        count = int(parts[0])
    except ValueError as error:
        raise AnalysisError(
            "a limit is a whole number",
            hint="Give a whole number, for example 50.",
        ) from error
    if not 1 <= count <= max_rows:
        raise AnalysisError(
            f"a limit is between 1 and {max_rows}",
            hint="Give a number inside the range, for example `limit|100`.",
        )
    return Step(kind, (str(count),))


def parse_aggregations(text: str) -> list[tuple[str, str, str]]:
    """`n=count,revenue=sum:total` as (name, function, field) triples."""
    out: list[tuple[str, str, str]] = []
    for item in (t for t in text.split(",") if t.strip()):
        name, sep, spec = item.partition("=")
        if not sep:
            raise AnalysisError(
                f"invalid aggregation {item.strip()!r}: expected name=function:field (or name=count)",
                hint="Write each result as name=function:field, for example revenue=sum:total or n=count.",
            )
        name = name.strip()
        function, _, target = spec.partition(":")
        function, target = function.strip().lower(), target.strip()
        if not _NAME.fullmatch(name) or name == "_id":
            raise AnalysisError(
                f"{name!r} is not a usable result name",
                hint="Use letters, digits and the underscore, and start with a letter, for example total.",
            )
        if function not in FUNCTIONS:
            raise AnalysisError(
                f"unknown function {function!r}; use one of: "
                + ", ".join(FUNCTIONS),
                hint=f"Write each result as name=function:field using one of: {', '.join(FUNCTIONS)}, for example revenue=sum:total or n=count.",
            )
        if function == "count" and target:
            raise AnalysisError(
                "count takes no field",
                hint="Write it as n=count, with no field.",
            )
        if function != "count" and not target:
            raise AnalysisError(
                f"{function} needs a field, as {function}:field",
                hint="Write the function with a field, for example `sum:price`.",
            )
        out.append((name, function, target))
    if not out:
        raise AnalysisError(
            "a group needs at least one result, such as n=count",
            hint="Add a result, for example `n=count`.",
        )
    names = [n for n, _, _ in out]
    if len(set(names)) != len(names):
        raise AnalysisError(
            "two results have the same name",
            hint="Give each result its own name.",
        )
    return out


# ---------------------------------------------------------------------- scope


@dataclass
class Scope:
    """What the fields can be called at one point of the analysis."""

    root: ObjectType | None
    joined: dict[str, ObjectType | None] = field(default_factory=dict)
    names: tuple[str, ...] | None = None  # after a group, only these exist

    def knows(self, path: str) -> bool:
        first = path.split(".")[0]
        if self.names is not None:
            return first in self.names
        if first in self.joined:
            below = self.joined[first]
            rest = path.partition(".")[2]
            return (
                not rest
                or below is None
                or find_field(below, rest) is not None
            )
        if self.root is None:
            return True
        return path == "_id" or find_field(self.root, path) is not None


@dataclass
class Built:
    """
    The result of reading steps: the pipeline and the Python for it.
    """

    pipeline: list[dict[str, Any]]
    python: str
    columns_hint: tuple[str, ...] = ()
    by: tuple[str, ...] = ()
    measures: tuple[str, ...] = ()


class _Builder:
    """Applies the steps one by one to a Frame and to the Python behind it."""

    def __init__(
        self,
        view: ModelView,
        roots: Mapping[str, ObjectType | None],
        models: Mapping[str, ModelView],
    ) -> None:
        self.roots = roots
        self.models = models
        self.scope = Scope(roots.get(view.collection))
        self.frame: Frame[Any] = Frame(view.model)
        self.code = _Code(view)
        self.grouped = False
        self.joined_from: dict[str, str] = {}
        self.by: tuple[str, ...] = ()
        self.measures: tuple[str, ...] = ()

    def apply(self, step: Step) -> None:
        handler = {
            "filter": self.filter,
            "join": self.join,
            "group": self.group,
            "sort": self.sort,
        }.get(step.kind, self.limit)
        handler(step.args)

    def filter(self, a: Sequence[str]) -> None:
        scope = self.scope
        _need(scope, a[0])
        try:
            flt = build_filter(
                [parse_condition(f"{a[0]}|{a[1]}|{a[2]}")],
                None if a[0].split(".")[0] in scope.joined else scope.root,
                id_types(self.models),
            )
        except FilterError as error:
            raise AnalysisError(
                str(error),
                hint=error.beanie_hint
                or "Write the filter as field|operator|value.",
            ) from error
        self.frame = self.frame.filter(flt)
        self.code.add(f".filter({self.code.condition(a[0], flt, scope)})")

    def join(self, a: Sequence[str]) -> None:
        scope, code = self.scope, self.code
        other = self.models.get(a[0])
        if other is None:
            raise AnalysisError(
                f"{a[0]!r} is not a collection you can join here",
                hint="Join one of the collections that you may read.",
            )
        if scope.names is not None:
            raise AnalysisError(
                "join before grouping, not after",
                hint="Move the join step above the group step.",
            )
        _need(scope, a[1])
        alias = other.model.__name__.lower()
        if scope.root is not None and scope.root.field(alias) is not None:
            raise AnalysisError(
                f"the joined result would be called {alias!r}, which is "
                "already a field",
                hint="Choose another name for the joined result.",
            )
        if alias in scope.joined:
            raise AnalysisError(
                f"the join of {a[0]!r} would be called {alias!r}, which the "
                f"earlier join of {self.joined_from[alias]!r} already uses",
                hint="A joined result is named after its model in lower case, "
                "and two joins cannot share a name: change or remove one of "
                "the two joins.",
            )
        right = a[2]
        try:
            if right != "_id":
                field_at(other.model, right)
        except ModelAdminError as error:
            raise AnalysisError(
                f"{a[0]}: {error}",
                hint=error.beanie_hint
                or "Name a field of the joined collection, or _id.",
            ) from error
        self.frame = self.frame.join(
            other.model, left_on=a[1], right_on=right, how=a[3]
        )
        scope.joined[alias] = self.roots.get(other.collection)
        self.joined_from[alias] = a[0]
        code.use(other.model)
        code.add(
            f".join({other.model.__name__}, left_on={code.ref(a[1], scope)}, "
            f"right_on={right!r}, how={a[3]!r})"
        )

    def measure(
        self, name: str, function: str, target: str
    ) -> tuple[Accumulator, str]:
        """One measure of a group step, and the Python that makes it."""
        if function == "count":
            return Count(), f"{name}=Count()"
        _need(self.scope, target)
        self.code.import_agg(function.capitalize())
        return (
            _ACCUMULATORS[function](target),
            f"{name}={function.capitalize()}"
            f"({self.code.ref(target, self.scope)})",
        )

    def group(self, a: Sequence[str]) -> None:
        scope, code = self.scope, self.code
        keys = [k for k in a[0].split(",") if k]
        for key in keys:
            _need(scope, key)
        aggs = parse_aggregations(a[1])
        made: dict[str, Accumulator] = {}
        pieces = []
        for name, function, target in aggs:
            made[name], piece = self.measure(name, function, target)
            pieces.append(piece)
        if any(f == "count" for _, f, _ in aggs):
            code.import_agg("Count")
        self.frame = self.frame.group_by(*keys).agg(**made)
        code.add(
            ".group_by("
            + ", ".join(code.ref(k, scope) for k in keys)
            + ").agg("
            + ", ".join(pieces)
            + ")"
        )
        # a grouped Frame always knows its columns: the keys, then the results
        columns = tuple(cast(list[str], self.frame.columns))
        self.scope = Scope(None, names=columns)
        self.grouped = True
        self.by = columns[: len(keys)]
        self.measures = tuple(made)

    def sort(self, a: Sequence[str]) -> None:
        _need(self.scope, a[0])
        try:
            self.frame = self.frame.sort(
                f"{'-' if a[1] == 'desc' else '+'}{a[0]}"
            )
        except QueryError as error:
            # sorts in a row are one sort: a field can be in it once
            raise AnalysisError(
                f"the sort already has the field {a[0]!r}: sort by a field "
                "once, or put another step between the two sorts",
                hint="Remove one of the two sorts, or put a step between them.",
            ) from error
        self.code.add(f".sort({('-' if a[1] == 'desc' else '') + a[0]!r})")

    def limit(self, a: Sequence[str]) -> None:
        self.frame = self.frame.limit(int(a[0]))
        self.code.add(f".limit({a[0]})")


def build(
    view: ModelView,
    steps: Sequence[Step],
    roots: Mapping[str, ObjectType | None],
    models: Mapping[str, ModelView],
) -> Built:
    """
    A Frame from steps, checked against the schemas in `roots` (collection ->
    fields). `models` are the other models a join may use.
    """
    builder = _Builder(view, roots, models)
    for step in steps:
        builder.apply(step)
    pipeline = builder.frame.get_aggregation_pipeline()
    return Built(
        pipeline,
        builder.code.render(),
        by=builder.by if builder.grouped else (),
        measures=builder.measures if builder.grouped else (),
    )


def _need(scope: Scope, path: str) -> None:
    if not scope.knows(path):
        raise AnalysisError(
            f"there is no field {path!r} at this step",
            hint="Pick a field that exists at this step; the forms under Add a "
            "step offer the fields in their Field boxes.",
        )


def _format_datetime(value: dt.datetime) -> tuple[str, set[str]]:
    """Render a `datetime` as clean Python (`datetime(2025, 1, 1, tzinfo=timezone.utc)`)."""
    args: list[str] = [str(value.year), str(value.month), str(value.day)]
    if value.hour or value.minute or value.second or value.microsecond:
        args.extend((str(value.hour), str(value.minute)))
        if value.second or value.microsecond:
            args.append(str(value.second))
            if value.microsecond:
                args.append(str(value.microsecond))
    needed: set[str] = {"datetime"}
    if value.tzinfo is not None:
        if value.tzinfo == dt.UTC:
            args.append("tzinfo=timezone.utc")
            needed.add("timezone")
        else:
            offset = value.utcoffset()
            if offset is not None:
                args.append(
                    f"tzinfo=timezone(timedelta(seconds={int(offset.total_seconds())}))"
                )
                needed.update(("timezone", "timedelta"))
    return f"datetime({', '.join(args)})", needed


class _Code:
    """The Python behind the steps, collected as they are read."""

    def __init__(self, view: ModelView) -> None:
        self.view = view
        self.lines: list[str] = []
        self.models: dict[str, set[str]] = {
            view.model.__module__: {view.model.__name__}
        }
        self.aggs: set[str] = set()
        self.extra: set[str] = set()
        self.datetime_imports: set[str] = set()

    def use(self, model: type[Any]) -> None:
        self.models.setdefault(model.__module__, set()).add(model.__name__)

    def import_agg(self, name: str) -> None:
        self.aggs.add(name)

    def add(self, line: str) -> None:
        self.lines.append(line)
        if "ObjectId(" in line:
            self.extra.add("from bson import ObjectId")
        if "datetime." in line:
            self.extra.add("import datetime")
        if "Decimal128(" in line:
            self.extra.add("from bson import Decimal128")

    def ref(self, path: str, scope: Scope) -> str:
        """`Order.status` when that works as a field reference, else a string."""
        parts = path.split(".")
        plain = all(_IDENT.fullmatch(p) for p in parts)
        if plain and scope.names is None and parts[0] not in scope.joined:
            try:
                if field_at(self.view.model, path).path == path:
                    return f"{self.view.model.__name__}.{path}"
            except ModelAdminError:
                pass
        return repr(path)

    def _format_value(self, value: Any) -> str:
        if isinstance(value, dt.datetime):
            rendered, needed = _format_datetime(value)
            self.datetime_imports.update(needed)
            return rendered
        return repr(value)

    def condition(
        self, path: str, flt: Mapping[str, Any], scope: Scope
    ) -> str:
        """
        A filter as `Order.status == 'paid'` when it is a plain comparison of
        a model field, else as the dict itself.
        """
        name = self.ref(path, scope)
        if name != repr(path) and len(flt) == 1:
            (stored, test), *_ = flt.items()
            if stored == path:
                if not isinstance(test, Mapping):
                    return f"{name} == {self._format_value(test)}"
                if len(test) == 1:
                    ((op, value),) = test.items()
                    symbol = _COMPARISONS.get(op)
                    if symbol is not None:
                        return f"{name} {symbol} {self._format_value(value)}"
        return pprint.pformat(flt, width=200)

    def render(self) -> str:
        imports = [
            f"from {module} import {', '.join(sorted(names))}"
            for module, names in sorted(self.models.items())
        ]
        if self.aggs:
            imports.insert(
                0, f"from beanie.agg import {', '.join(sorted(self.aggs))}"
            )
        imports.insert(0, "from beanie.queries import Frame")
        extra = set(self.extra)
        if self.datetime_imports:
            extra.add(
                f"from datetime import {', '.join(sorted(self.datetime_imports))}"
            )
        imports = [*sorted(extra), *imports]
        chain = "".join(f"\n    {line}" for line in self.lines)
        return (
            "\n".join(imports)
            + f"\n\nrows = await (\n    Frame({self.view.model.__name__})"
            + chain
            + "\n    .to_list()\n)\n"
        )
