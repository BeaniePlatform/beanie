"""
The Frame code that stands for a query, as text.

A client that wrote a pipeline gets the same question as Beanie code, so it
can be copied into a program. The text is only shown, never run.

Every piece is checked by building it: a recognised shape (`$match`, `$sort`,
a `$group` with its `$project`, a `$lookup` with its `$unwind`, ...) is
written as the Frame step, then the real step is built from what was written
and compared with the stages it stands for. Only an equal pair is used. A
stage that has no step, or does not come out equal, is written with
`raw_stage`, so the text always means exactly the pipeline it came from.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Callable, Mapping, Sequence
from keyword import iskeyword
from operator import methodcaller
from typing import Any

from beanie import agg
from beanie._odm.queries.pipeline import PipelineBuilder
from beanie.agg import At, Col, IsNull, Op, When
from beanie.exceptions import BeanieError
from beanie.platform.explore._spec import Query

LINE = 100
_SURROGATE = re.compile(r"[\ud800-\udfff]")
_FIELD_ACCUMULATORS = {
    next(iter(cls("f").compile())): cls
    for cls in (
        agg.Sum,
        agg.Avg,
        agg.Min,
        agg.Max,
        agg.First,
        agg.Last,
        agg.Push,
        agg.AddToSet,
        agg.Std,
        agg.StdPop,
    )
}
Stage = Mapping[str, Any]


def literal(value: Any) -> str:
    """A JSON-like value as Python text with double quotes."""
    if isinstance(value, str):
        # a lone surrogate has no UTF-8 form: it is written as an escape, so
        # the text can be encoded and read back as the same string
        return _SURROGATE.sub(
            lambda found: f"\\u{ord(found.group()):04x}",
            json.dumps(value, ensure_ascii=False),
        )
    if value is None or isinstance(value, bool):
        return repr(value)
    if isinstance(value, int | float):
        return repr(value)
    if isinstance(value, list | tuple):
        return "[" + ", ".join(literal(item) for item in value) + "]"
    if isinstance(value, Mapping):
        return (
            "{"
            + ", ".join(
                f"{literal(k)}: {literal(v)}" for k, v in value.items()
            )
            + "}"
        )
    return repr(value)


def _exact(left: Any, right: Any) -> bool:
    """Equal with the type of every value and the order of every key. Python
    says `True == 1` and `-0.0 == 0` and ignores the order of keys; a stage
    where those differ is another stage (`$sum: true` counts nothing, the
    order of a `$project` is the order of its fields), so the text of a stage
    is only used when the step makes exactly it."""
    if isinstance(left, Mapping) and isinstance(right, Mapping):
        return list(left) == list(right) and all(
            _exact(left[key], right[key]) for key in left
        )
    if isinstance(left, list | tuple) and isinstance(right, list | tuple):
        return len(left) == len(right) and all(
            _exact(a, b) for a, b in zip(left, right, strict=True)
        )
    return type(left) is type(right) and bool(left == right)


class _Built(list[dict[str, Any]]):
    """The stages that a step made; they are equal to others only when
    exactly equal (`_exact`)."""

    def __eq__(self, other: object) -> bool:
        return _exact(self, other)

    def __ne__(self, other: object) -> bool:
        return not _exact(self, other)

    __hash__ = None  # type: ignore[assignment]


def _built(apply: Callable[[PipelineBuilder], Any]) -> _Built:
    """The stages that a step makes, or none if the step does not fit."""
    try:
        return _Built(apply(PipelineBuilder()).get_aggregation_pipeline())
    except BeanieError:
        return _Built()


def _keyword_ok(name: Any) -> bool:
    """Whether a column name can stand as a keyword argument in the text: a
    plain Python name that is not a reserved word, not private and not
    `self` (the step is a method, `self=` would be a second `self`). Any other
    name would make text that does not parse or means another pipeline, so
    the stage is written with `raw_stage`, where the name is a literal."""
    return (
        isinstance(name, str)
        and name.isidentifier()
        and name.isascii()
        and not iskeyword(name)
        and name != "self"
        and not name.startswith("_")
    )


def _path(value: Any) -> str | None:
    """`"$a.b"` as `a.b`; anything else (an expression, or a variable such as
    `"$$ROOT"` or `"$$value.x"`) as nothing."""
    if (
        isinstance(value, str)
        and value.startswith("$")
        and not value.startswith("$$")
        and len(value) > 1
    ):
        return value[1:]
    return None


# Each recognizer reads the stages from `start` and returns the text of the
# step and how many stages it stands for, or nothing.
Found = tuple[str, int] | None


def _simple(stages: Sequence[Stage], start: int) -> Found:
    stage = stages[start]
    ((name, spec),) = stage.items()
    step = _plain_step(name, spec)
    if step is None:
        return None
    text, check = step
    return (text, 1) if _built(check) == [stage] else None


def _plain_step(
    name: str, spec: Any
) -> tuple[str, Callable[[PipelineBuilder], Any]] | None:
    """The text of the step for a stage and the call that builds it."""
    if name == "$match" and isinstance(spec, Mapping):
        return f".filter({literal(spec)})", methodcaller("filter", spec)
    if name == "$limit" and isinstance(spec, int):
        return f".limit({spec})", methodcaller("limit", spec)
    if name == "$skip" and isinstance(spec, int):
        return f".skip({spec})", methodcaller("skip", spec)
    if name == "$count" and isinstance(spec, str):
        return f".count({literal(spec)})", methodcaller("count", spec)
    if (
        name == "$sample"
        and isinstance(spec, Mapping)
        and isinstance(spec.get("size"), int)
    ):
        size = spec["size"]
        return f".sample({size})", methodcaller("sample", size)
    if name == "$unwind" and isinstance(spec, str) and _path(spec):
        field = _path(spec) or ""
        return f".explode({literal(field)})", methodcaller("explode", field)
    if name == "$unionWith" and isinstance(spec, str) and spec:
        return f".union({literal(spec)})", methodcaller("union", spec)
    if name == "$sort" and isinstance(spec, Mapping) and spec:
        keys = [
            ("-" if direction == -1 else "") + str(key)
            for key, direction in spec.items()
        ]
        listed = ", ".join(literal(key) for key in keys)
        return f".sort({listed})", methodcaller("sort", *keys)
    if (
        name == "$project"
        and isinstance(spec, Mapping)
        and spec
        and all(value == 1 for value in spec.values())
    ):
        names = [str(key) for key in spec]
        listed = ", ".join(literal(item) for item in names)
        return f".select({listed})", methodcaller("select", *names)
    return None


# the accumulators that can be a column over a window: every accumulator of
# a field has `.over`
_WINDOWED: dict[str, Any] = {
    cls.__name__: cls for cls in _FIELD_ACCUMULATORS.values()
}


def _window_text(window: Any) -> tuple[str, Any] | None:
    """The text and the value of `window=` for a window of a stage."""
    if not isinstance(window, Mapping):
        return None
    for key, cls in (("documents", agg.Rows), ("range", agg.Range)):
        bounds = window.get(key)
        if not isinstance(bounds, list) or len(bounds) != 2:
            continue
        unit = window.get("unit")
        if key == "documents" and unit is None:
            low, high = bounds
            return f"{cls.__name__}({literal(low)}, {literal(high)})", cls(
                low, high
            )
        if key == "range" and (unit is None or isinstance(unit, str)):
            low, high = bounds
            if unit is None:
                return (
                    f"Range({literal(low)}, {literal(high)})",
                    agg.Range(low, high),
                )
            return (
                f"Range({literal(low)}, {literal(high)}, unit={literal(unit)})",
                agg.Range(low, high, unit=unit),
            )
    return None


def _over_arguments(
    spec: Mapping[str, Any],
) -> tuple[list[str], dict[str, Any]] | None:
    """The `partition_by=` and `sort=` of a window stage: text and values."""
    arguments: list[str] = []
    options: dict[str, Any] = {}
    if "partitionBy" in spec:
        path = _path(spec["partitionBy"])
        if path is None:
            return None
        arguments.append(f"partition_by={literal(path)}")
        options["partition_by"] = path
    sort_by = spec.get("sortBy")
    if isinstance(sort_by, Mapping) and len(sort_by) == 1:
        ((key, direction),) = sort_by.items()
        label = ("-" if direction == -1 else "") + str(key)
        arguments.append(f"sort={literal(label)}")
        options["sort"] = label
    elif sort_by is not None:
        return None
    return arguments, options


def _moving(stages: Sequence[Stage], start: int) -> Found:
    """`with_columns(name=ExpMovingAvg("f", alpha=0.5).over(sort=...))`."""
    spec = stages[start].get("$setWindowFields")
    if not isinstance(spec, Mapping) or not set(spec) <= {
        "partitionBy",
        "sortBy",
        "output",
    }:
        return None
    output = spec.get("output")
    if not isinstance(output, Mapping) or len(output) != 1:
        return None
    ((column, body),) = output.items()
    if not _keyword_ok(column):
        return None
    inner = body.get("$expMovingAvg") if isinstance(body, Mapping) else None
    if not isinstance(inner, Mapping) or len(body) != 1:
        return None
    field = _path(inner.get("input"))
    if field is None:
        return None
    if set(inner) == {"input", "alpha"}:
        weight = {"alpha": inner["alpha"]}
    elif set(inner) == {"input", "N"}:
        weight = {"n": inner["N"]}
    else:
        return None
    over = _over_arguments(spec)
    if over is None:
        return None
    arguments, options = over
    if "sort" not in options:
        return None  # an exponential average needs the order of the rows
    average = agg.ExpMovingAvg(field, **weight)

    def build(builder: PipelineBuilder) -> Any:
        return builder.with_columns(**{str(column): average.over(**options)})

    given = ", ".join(f"{k}={literal(v)}" for k, v in weight.items())
    text = (
        f".with_columns({column}=ExpMovingAvg({literal(field)}, {given})"
        f".over({', '.join(arguments)}))"
    )
    return (text, 1) if _built(build) == [dict(stages[start])] else None


def _fill(stages: Sequence[Stage], start: int) -> Found:
    """`forward_fill` and `backward_fill`: one `$fill` stage with locf."""
    spec = stages[start].get("$fill")
    if not isinstance(spec, Mapping):
        return None
    output = spec.get("output")
    sort_by = spec.get("sortBy")
    if not isinstance(output, Mapping) or not isinstance(sort_by, Mapping):
        return None
    fields = [str(name) for name in output]
    parts = spec.get("partitionByFields")
    if any(direction not in (1, -1) for direction in sort_by.values()):
        return None
    for verb, flip in (("forward_fill", 1), ("backward_fill", -1)):
        keys = [
            ("-" if direction * flip == -1 else "") + str(key)
            for key, direction in sort_by.items()
        ]
        if not keys:
            return None
        sort: Any = keys[0] if len(keys) == 1 else keys
        extra: dict[str, Any] = {}
        shown = ""
        if parts is not None:
            if not isinstance(parts, list):
                return None
            extra["partition_by"] = parts[0] if len(parts) == 1 else parts
            shown = f", partition_by={literal(extra['partition_by'])}"
        names = ", ".join(literal(f) for f in fields)
        text = f".{verb}({names}, sort={literal(sort)}{shown})"

        def build(
            builder: PipelineBuilder,
            verb: str = verb,
            sort: Any = sort,
            extra: dict[str, Any] = extra,
        ) -> Any:
            return getattr(builder, verb)(*fields, sort=sort, **extra)

        if _built(build) == [dict(stages[start])]:
            return text, 1
    return None


def _densify(stages: Sequence[Stage], start: int) -> Found:
    """`densify(field, step=..., unit=..., partition_by=..., bounds=...)`."""
    spec = stages[start].get("$densify")
    if not isinstance(spec, Mapping) or not isinstance(spec.get("field"), str):
        return None
    span = spec.get("range")
    if not isinstance(span, Mapping) or "step" not in span:
        return None
    kwargs: dict[str, Any] = {"step": span["step"]}
    if "unit" in span:
        kwargs["unit"] = span["unit"]
    parts = spec.get("partitionByFields")
    if parts is not None:
        if not isinstance(parts, list):
            return None
        kwargs["partition_by"] = parts[0] if len(parts) == 1 else parts
    bounds = span.get("bounds")
    default = "full" if parts is None else "partition"
    if bounds != default:
        plain = (int, float, str)
        if isinstance(bounds, list) and not all(
            isinstance(item, plain) for item in bounds
        ):
            return None
        kwargs["bounds"] = bounds
    field = spec["field"]

    def build(builder: PipelineBuilder) -> Any:
        return builder.densify(field, **kwargs)

    given = ", ".join(f"{k}={literal(v)}" for k, v in kwargs.items())
    text = f".densify({literal(field)}, {given})"
    return (text, 1) if _built(build) == [dict(stages[start])] else None


def _window(stages: Sequence[Stage], start: int) -> Found:
    """One column over a window: `with_columns(name=Sum("f").over(...))`."""
    spec = stages[start].get("$setWindowFields")
    if not isinstance(spec, Mapping) or not set(spec) <= {
        "partitionBy",
        "sortBy",
        "output",
    }:
        return None
    output = spec.get("output")
    if not isinstance(output, Mapping) or len(output) != 1:
        return None
    ((column, body),) = output.items()
    if not _keyword_ok(column) or not isinstance(body, Mapping):
        return None
    plain = {k: v for k, v in body.items() if k != "window"}
    text_of_accumulator = _accumulator(plain)
    if text_of_accumulator is None or text_of_accumulator == "Count()":
        return None
    cls_name, _, rest = text_of_accumulator.partition("(")
    accumulator = _WINDOWED[cls_name](json.loads(rest[:-1]))
    over = _over_arguments(spec)
    if over is None:
        return None
    arguments, options = over
    if "window" in body:
        try:
            shown = _window_text(body["window"])
        except BeanieError:
            return None  # bounds that Rows and Range do not accept
        if shown is None:
            return None
        arguments.append(f"window={shown[0]}")
        options["window"] = shown[1]

    def build(builder: PipelineBuilder) -> Any:
        return builder.with_columns(
            **{str(column): accumulator.over(**options)}
        )

    text = (
        f".with_columns({column}={cls_name}("
        f"{rest[:-1]}).over({', '.join(arguments)}))"
    )
    return (text, 1) if _built(build) == [dict(stages[start])] else None


def _count(stages: Sequence[Stage], start: int) -> Found:
    """`count(name)` is four stages (a row with 0 when there are no rows)."""
    group = stages[start].get("$group")
    if not isinstance(group, Mapping) or len(group) != 2:
        return None
    names = [key for key in group if key != "_id"]
    if len(names) != 1 or not isinstance(names[0], str):
        return None
    name = names[0]
    found = [dict(stage) for stage in stages[start : start + 4]]
    if _built(methodcaller("count", name)) != found:
        return None
    return f".count({literal(name)})", 4


_MAX_EXPRESSION_DEPTH = 12


def _expression(value: Any, depth: int = 0) -> tuple[str, Any] | None:
    """An expression of a stage as the text of Frame code and the object that
    the text stands for: a field is `Col`, `{"$lte": [f, None]}`
    is `IsNull`, `$cond` is `When`, `$arrayElemAt` is `At`, any other
    operator is `Op`. The caller builds the step with the objects and uses
    the text only when the step makes exactly the stage."""
    if depth > _MAX_EXPRESSION_DEPTH:
        return None
    if isinstance(value, str):
        if value.startswith("$"):
            path = _path(value)
            return (f"Col({literal(path)})", Col(path)) if path else None
        return literal(value), value
    if isinstance(value, float) and not math.isfinite(value):
        return None  # `inf` and `nan` are not text that the reader takes
    if value is None or isinstance(value, bool | int | float):
        return literal(value), value
    if isinstance(value, list):
        items = [_expression(item, depth + 1) for item in value]
        if any(item is None for item in items):
            return None
        pairs = [item for item in items if item is not None]
        return (
            "[" + ", ".join(text for text, _ in pairs) + "]",
            [obj for _, obj in pairs],
        )
    if not isinstance(value, Mapping) or len(value) != 1:
        return None
    ((operator, argument),) = value.items()
    if not isinstance(operator, str) or not operator.startswith("$"):
        return None
    arguments = argument if isinstance(argument, list) else [argument]
    parts = [_expression(item, depth + 1) for item in arguments]
    if any(part is None for part in parts):
        return None
    found = [part for part in parts if part is not None]
    texts = [text for text, _ in found]
    objects = [obj for _, obj in found]
    if operator == "$cond" and len(found) == 3:
        return f"When({', '.join(texts)})", When(*objects)
    if operator == "$arrayElemAt" and len(found) == 2:
        path = _path(arguments[0])
        index = arguments[1]
        if path is not None and isinstance(index, int):
            return f"At({literal(path)}, {index})", At(path, index)
    if (
        operator == "$lte"
        and len(found) == 2
        and arguments[1] is None
        and _path(arguments[0]) is not None
    ):
        path = str(_path(arguments[0]))
        return f"IsNull({literal(path)})", IsNull(path)
    return (
        f"Op({', '.join([literal(operator), *texts])})",
        Op(operator, *objects),
    )


def _group_accumulator(spec: Any) -> tuple[str, Any] | None:
    """The text and the object of one accumulator of a `$group`: the plain
    ones, `Median` and `Quantile`, and `Sum`, `Avg`... of an expression."""
    text = _accumulator(spec)
    if text is not None:
        return text, _objects({"x": text})["x"]
    if not isinstance(spec, Mapping) or len(spec) != 1:
        return None
    ((operator, value),) = spec.items()
    if operator in ("$median", "$percentile") and isinstance(value, Mapping):
        path = _path(value.get("input"))
        if path is None:
            return None
        if operator == "$median":
            return (
                f"Median({literal(path)}, approximate=True)",
                agg.Median(path, approximate=True),
            )
        quantiles = value.get("p")
        if isinstance(quantiles, list):
            return (
                f"Quantile({literal(path)}, {literal(quantiles)})",
                agg.Quantile(path, quantiles),
            )
        return None
    cls = _FIELD_ACCUMULATORS.get(operator)
    if cls is None:
        return None
    inner = _expression(value)
    if inner is None:
        return None
    return f"{cls.__name__}({inner[0]})", cls(inner[1])


def _group(stages: Sequence[Stage], start: int) -> Found:
    if start + 1 >= len(stages):
        return None
    group = stages[start].get("$group")
    project = stages[start + 1].get("$project")
    if not isinstance(group, Mapping) or not isinstance(project, Mapping):
        return None
    identity = group.get("_id")
    keys: list[tuple[str, str, Any]] = []
    if isinstance(identity, Mapping):
        for name, value in identity.items():
            path = _path(value)
            if path is not None:
                keys.append((str(name), literal(path), path))
                continue
            key = _expression(value)
            if key is None:
                return None
            keys.append((str(name), key[0], key[1]))
    elif identity is not None:
        return None
    accumulators: dict[str, tuple[str, Any]] = {}
    for name, spec in group.items():
        if name == "_id":
            continue
        if not _keyword_ok(name):
            return None
        found_accumulator = _group_accumulator(spec)
        if found_accumulator is None:
            return None
        accumulators[str(name)] = found_accumulator
    arguments: list[str] = []
    keyword = False
    for name, shown, source in keys:
        if (
            not keyword
            and isinstance(source, str)
            and name == source.rsplit(".", 1)[-1]
        ):
            arguments.append(shown)
        else:
            if not _keyword_ok(name):
                return None
            keyword = True
            arguments.append(f"{name}={shown}")
    inner = ", ".join(
        f"{name}={text}" for name, (text, _) in accumulators.items()
    )
    text = f".group_by({', '.join(arguments)}).agg({inner})"

    def build(builder: PipelineBuilder) -> Any:
        named = {name: source for name, _, source in keys}
        return builder.group_by(**named).agg(
            **{name: obj for name, (_, obj) in accumulators.items()}
        )

    expected = [dict(stages[start]), dict(stages[start + 1])]
    return (text, 2) if _built(build) == expected else None


def _accumulator(spec: Any) -> str | None:
    if not isinstance(spec, Mapping) or len(spec) != 1:
        return None
    ((operator, value),) = spec.items()
    if operator == "$sum" and value == 1:
        return "Count()"
    cls = _FIELD_ACCUMULATORS.get(operator)
    path = _path(value)
    if cls is None or path is None:
        return None
    return f"{cls.__name__}({literal(path)})"


def _objects(accumulators: Mapping[str, str]) -> dict[str, agg.Accumulator]:
    """The accumulators for the texts that `_accumulator` wrote."""
    classes = {cls.__name__: cls for cls in _FIELD_ACCUMULATORS.values()}
    made: dict[str, agg.Accumulator] = {}
    for name, text in accumulators.items():
        if text == "Count()":
            made[name] = agg.Count()
        else:
            cls_name, _, rest = text.partition("(")
            made[name] = classes[cls_name](json.loads(rest[:-1]))
    return made


def _outputs(spec: Any, skip: tuple[str, ...] = ()) -> dict[str, str] | None:
    """The text of each accumulator of a `$group` (or the output of a
    `$bucket`), or nothing if one of them has no text."""
    if not isinstance(spec, Mapping):
        return None
    texts: dict[str, str] = {}
    for name, value in spec.items():
        if name in skip:
            continue
        text = _accumulator(value)
        if not _keyword_ok(name) or not text:
            return None
        texts[str(name)] = text
    return texts


def _agg_text(texts: Mapping[str, str]) -> str:
    return ", ".join(f"{name}={text}" for name, text in texts.items())


def _time_bucket(stages: Sequence[Stage], start: int) -> Found:
    if start + 2 >= len(stages):
        return None
    group = stages[start].get("$group")
    identity = group.get("_id") if isinstance(group, Mapping) else None
    if not isinstance(identity, Mapping) or not identity:
        return None
    cut: tuple[str, Any] | None = None
    by: list[str] = []
    for name, value in identity.items():
        if isinstance(value, Mapping):
            if cut is not None or list(value) != ["$dateTrunc"]:
                return None
            cut = (str(name), value["$dateTrunc"])
        else:
            path = _path(value)
            if path is None:
                return None
            by.append(path)
    if cut is None or not isinstance(cut[1], Mapping):
        return None
    label, trunc = cut
    field = _path(trunc.get("date"))
    unit = trunc.get("unit")
    zone = trunc.get("timezone")
    every = trunc.get("binSize")
    if field is None or not isinstance(unit, str) or not isinstance(zone, str):
        return None
    if every is not None and (
        isinstance(every, bool) or not isinstance(every, int)
    ):
        return None
    texts = _outputs(group, ("_id",))
    if texts is None:
        return None
    arguments = [literal(field), literal(unit)]
    if every is not None:
        arguments.append(f"every={every}")
    if label != "bucket":
        arguments.append(f"as_={literal(label)}")
    if zone != "UTC":
        arguments.append(f"timezone={literal(zone)}")
    if by:
        arguments.append(f"by={literal(by)}")

    def build(builder: PipelineBuilder) -> Any:
        return builder.time_bucket(
            field, unit, every=every, as_=label, timezone=zone, by=by
        ).agg(**_objects(texts))

    found = [dict(stage) for stage in stages[start : start + 3]]
    if _built(build) != found:
        return None
    return f".time_bucket({', '.join(arguments)}).agg({_agg_text(texts)})", 3


def _bucket(stages: Sequence[Stage], start: int) -> Found:
    if start + 1 >= len(stages):
        return None
    stage = stages[start]
    spec = stage.get("$bucket", stage.get("$bucketAuto"))
    if not isinstance(spec, Mapping):
        return None
    field = _path(spec.get("groupBy"))
    texts = _outputs(spec.get("output"))
    if field is None or texts is None:
        return None
    options: dict[str, Any] = {}
    if "$bucket" in stage:
        options["boundaries"] = spec.get("boundaries")
        if "default" in spec:
            options["default"] = spec["default"]
    else:
        options["auto"] = spec.get("buckets")
    if not _finite(options):
        return None
    options_text = ", ".join(f"{k}={literal(v)}" for k, v in options.items())

    def build(builder: PipelineBuilder) -> Any:
        return builder.bucket(field, **options).agg(**_objects(texts))

    found = [dict(item) for item in stages[start : start + 2]]
    if _built(build) != found:
        return None
    return (
        f".bucket({literal(field)}, {options_text}).agg({_agg_text(texts)})",
        2,
    )


def _pivot(stages: Sequence[Stage], start: int) -> Found:
    if start + 4 >= len(stages):
        return None
    group = stages[start].get("$group")
    identity = group.get("_id") if isinstance(group, Mapping) else None
    if not isinstance(identity, Mapping) or len(identity) != 2:
        return None
    paths = [_path(value) for value in identity.values()]
    texts = _outputs(group, ("_id",))
    if None in paths or texts is None or list(texts) != ["value"]:
        return None
    index, on = (str(path) for path in paths)
    found = [dict(stage) for stage in stages[start : start + 5]]
    value = texts["value"]
    for given in (None, value):
        objects = None if given is None else _objects(texts)["value"]

        def build(builder: PipelineBuilder, objects: Any = objects) -> Any:
            return builder.pivot(index=index, on=on, value=objects)

        if _built(build) == found:
            tail = "" if given is None else f", value={given}"
            return f".pivot(index={literal(index)}, on={literal(on)}{tail})", 5
    return None


def _unpivot(stages: Sequence[Stage], start: int) -> Found:
    if start + 2 >= len(stages):
        return None
    spec = stages[start].get("$set")
    project = stages[start + 2].get("$project")
    if not isinstance(spec, Mapping) or list(spec) != ["_unpivot"]:
        return None
    items = spec["_unpivot"]
    if not isinstance(items, list) or not items:
        return None
    if not isinstance(project, Mapping) or not all(
        isinstance(item, Mapping) and len(item) == 2 for item in items
    ):
        return None
    variable, value = list(items[0])
    names = [item.get(variable) for item in items]
    if not all(isinstance(name, str) for name in names):
        return None
    index = [str(key) for key, mark in project.items() if mark == 1]
    arguments = [f"on={literal(names)}"]
    if index:
        arguments.append(f"index={literal(index)}")
    if variable != "variable":
        arguments.append(f"variable_name={literal(variable)}")
    if value != "value":
        arguments.append(f"value_name={literal(value)}")
    found = [dict(stage) for stage in stages[start : start + 3]]
    build = methodcaller(
        "unpivot",
        names,
        index,
        variable_name=variable,
        value_name=value,
    )
    if _built(build) != found:
        return None
    return f".unpivot({', '.join(arguments)})", 3


def _describe(stages: Sequence[Stage], start: int) -> Found:
    if start + 3 >= len(stages):
        return None
    project = stages[start + 1].get("$project")
    rows = project.get("rows") if isinstance(project, Mapping) else None
    if not isinstance(rows, list) or not rows:
        return None
    if not all(isinstance(row, Mapping) for row in rows):
        return None
    fields = [row.get("column") for row in rows]
    if not all(isinstance(field, str) for field in fields):
        return None
    found = [dict(stage) for stage in stages[start : start + 4]]
    listed = ", ".join(literal(field) for field in fields)
    for median in (False, True):
        build = methodcaller("describe", *fields, median=median)
        if _built(build) == found:
            tail = ", median=True" if median else ""
            return f".describe({listed}{tail})", 4
    return None


def _join(stages: Sequence[Stage], start: int) -> Found:
    if start + 1 >= len(stages):
        return None
    lookup = stages[start].get("$lookup")
    if not isinstance(lookup, Mapping):
        return None
    try:
        other = str(lookup["from"])
        left = str(lookup["localField"])
        right = str(lookup["foreignField"])
        label = str(lookup["as"])
    except KeyError:
        return None
    for how in ("inner", "left"):
        text = (
            f".join({literal(other)}, left_on={literal(left)}, "
            f"right_on={literal(right)}, how={literal(how)}, "
            f"as_={literal(label)})"
        )

        def build(builder: PipelineBuilder, how: str = how) -> Any:
            return builder.join(
                other, left_on=left, right_on=right, how=how, as_=label
            )

        if _built(build) == [dict(stages[start]), dict(stages[start + 1])]:
            return text, 2
    return None


def _finite(value: Any) -> bool:
    """No infinite or missing-number float anywhere in a value: the text
    would write `inf`, which the code reader does not read."""
    if isinstance(value, float):
        return math.isfinite(value)
    if isinstance(value, Mapping):
        return all(_finite(item) for item in value.values())
    if isinstance(value, list | tuple):
        return all(_finite(item) for item in value)
    return True


def _plain_value(value: Any) -> bool:
    """A value the text can write and the step reads as itself: no reference,
    no expression, no infinite number."""
    if value is None or isinstance(value, bool | int):
        return True
    if isinstance(value, float):
        return math.isfinite(value)
    return isinstance(value, str) and not value.startswith("$")


def _drop(stages: Sequence[Stage], start: int) -> Found:
    names = stages[start].get("$unset")
    if not isinstance(names, list) or not names:
        return None
    if not all(isinstance(name, str) for name in names):
        return None
    listed = ", ".join(literal(name) for name in names)
    found = [dict(stages[start])]
    if _built(methodcaller("drop", *names)) != found:
        return None
    return f".drop({listed})", 1


def _set(stages: Sequence[Stage], start: int) -> Found:
    """`$set` of plain values is `with_columns`, of `$ifNull` is `fill_null`."""
    spec = stages[start].get("$set")
    if not isinstance(spec, Mapping) or not spec:
        return None
    if not all(_keyword_ok(name) for name in spec):
        return None
    found = [dict(stages[start])]
    filled: dict[str, Any] = {}
    for name, value in spec.items():
        if (
            isinstance(value, Mapping)
            and list(value) == ["$ifNull"]
            and isinstance(value["$ifNull"], list)
            and len(value["$ifNull"]) == 2
            and value["$ifNull"][0] == f"${name}"
            and _plain_value(value["$ifNull"][1])
        ):
            filled[name] = value["$ifNull"][1]
    if len(filled) == len(spec):
        if _built(methodcaller("fill_null", **filled)) != found:
            return None
        inner = ", ".join(f"{k}={literal(v)}" for k, v in filled.items())
        return f".fill_null({inner})", 1
    if all(_plain_value(value) for value in spec.values()):
        if _built(methodcaller("with_columns", **spec)) != found:
            return None
        inner = ", ".join(f"{k}={literal(v)}" for k, v in spec.items())
        return f".with_columns({inner})", 1
    shown = {name: _expression(value) for name, value in spec.items()}
    if any(part is None for part in shown.values()):
        return None
    pairs = {name: part for name, part in shown.items() if part is not None}
    objects = {name: obj for name, (_, obj) in pairs.items()}
    if _built(methodcaller("with_columns", **objects)) != found:
        return None
    inner = ", ".join(f"{name}={text}" for name, (text, _) in pairs.items())
    return f".with_columns({inner})", 1


def _rename(stages: Sequence[Stage], start: int) -> Found:
    """`rename` is a `$set` of the old names and an `$unset` of the old names
    that are not new names."""
    spec = stages[start].get("$set")
    if not isinstance(spec, Mapping) or not spec:
        return None
    moves: dict[str, str] = {}
    for new, value in spec.items():
        old = _path(value)
        if old is None or not isinstance(new, str) or not _keyword_ok(old):
            return None
        moves[old] = new
    if len(moves) != len(spec):
        return None
    inner = ", ".join(f"{old}={literal(new)}" for old, new in moves.items())
    for used in (2, 1):
        found = [dict(stage) for stage in stages[start : start + used]]
        if len(found) == used and (
            _built(methodcaller("rename", **moves)) == found
        ):
            return f".rename({inner})", used
    return None


def _unique(stages: Sequence[Stage], start: int) -> Found:
    if start + 1 >= len(stages):
        return None
    group = stages[start].get("$group")
    if not isinstance(group, Mapping) or len(group) != 2:
        return None
    row = group.get("row")
    if not isinstance(row, Mapping) or len(row) != 1:
        return None
    ((operator, root),) = row.items()
    if root != "$$ROOT" or operator not in ("$first", "$last"):
        return None
    keep = operator[1:]
    identity = group.get("_id")
    fields: list[str] = []
    if isinstance(identity, Mapping):
        for value in identity.values():
            path = _path(value)
            if path is None:
                return None
            fields.append(path)
    elif identity != "$$ROOT":
        return None
    arguments = [literal(field) for field in fields]
    if keep == "last":
        arguments.append('keep="last"')
    found = [dict(stage) for stage in stages[start : start + 2]]
    build = methodcaller("unique", *fields, keep=keep)
    if _built(build) != found:
        return None
    return f".unique({', '.join(arguments)})", 2


def _lookup(stages: Sequence[Stage], start: int) -> Found:
    lookup = stages[start].get("$lookup")
    if not isinstance(lookup, Mapping):
        return None
    try:
        other = str(lookup["from"])
        left = str(lookup["localField"])
        right = str(lookup["foreignField"])
        label = str(lookup["as"])
    except KeyError:
        return None
    build = methodcaller(
        "lookup", other, left_on=left, right_on=right, as_=label
    )
    if _built(build) != [dict(stages[start])]:
        return None
    text = (
        f".lookup({literal(other)}, left_on={literal(left)}, "
        f"right_on={literal(right)}, as_={literal(label)})"
    )
    return text, 1


_RECOGNIZERS = (
    _count,
    _window,
    _moving,
    _fill,
    _densify,
    _join,
    _time_bucket,
    _bucket,
    _pivot,
    _unpivot,
    _describe,
    _lookup,
    _unique,
    _group,
    _rename,
    _set,
    _drop,
    _simple,
)


def _guarded(
    recognize: Callable[[Sequence[Stage], int], Found],
    stages: Sequence[Stage],
    position: int,
) -> Found:
    """What a recogniser finds, or nothing when the stage is so crooked that
    the recogniser fails on it. The stage comes from a client and the text is
    made before the query runs, so the contract (a stage that is not
    recognised is written with `raw_stage`) holds in this one place."""
    try:
        return recognize(stages, position)
    except BeanieError:
        return None


def _steps(stages: Sequence[Stage]) -> list[str]:
    steps: list[str] = []
    position = 0
    while position < len(stages):
        found: Found = None
        if len(stages[position]) == 1:
            for recognize in _RECOGNIZERS:
                found = _guarded(recognize, stages, position)
                if found:
                    break
        if found:
            text, used = found
            steps.append(text)
            position += used
        else:
            steps.append(f".raw_stage({literal(dict(stages[position]))})")
            position += 1
    return steps


def to_python(query: Query) -> str:
    """The Frame code for a query. One line, or a step to a line if long.

    The row limit of the query is a step of the code (`.limit(n)`), so the
    text returns as many rows as the query does. `show` is not: it only tells
    a client how to draw the answer and changes no row.
    """
    head = f"frame({literal(query.collection)})"
    steps = _steps(query.pipeline)
    if query.limit is not None:
        steps.append(f".limit({query.limit})")
    flat = head + "".join(steps)
    if len(flat) <= LINE or not steps:
        return flat
    lines = [f"    {head}", *(f"    {step}" for step in steps)]
    return "(\n" + "\n".join(lines) + "\n)"
