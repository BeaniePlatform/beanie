"""Checks of the arguments of a query, made at the call."""

import operator
from collections.abc import Collection, Iterator, Mapping, Sequence
from typing import Any, SupportsIndex

from pydantic import BaseModel
from pymongo.asynchronous.client_session import AsyncClientSession

from beanie._odm.enums import OnError
from beanie._odm.expressions import AggExpr
from beanie.exceptions import QueryError, UsageError


def refuse_agg_expr(value: object) -> None:
    """Refuse an `AggExpr` inside a raw pipeline stage or `Expr` dict."""
    if isinstance(value, AggExpr):
        raise QueryError(
            "AggExpr is an aggregation expression, not a field-path string; "
            'write f"${Model.field}" or "$" + str(Model.field)',
            hint='Write f"${Model.field}" or "$" + str(Model.field) when a '
            "string field path is needed in a raw pipeline or Expr().",
        )
    if isinstance(value, Mapping):
        for item in value.values():
            refuse_agg_expr(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            refuse_agg_expr(item)


def require_bool(
    name: str, value: object, *, hint: str | None = None
) -> None:
    """Refuse any value that is not a strict `bool` (True or False)."""
    if not isinstance(value, bool):
        raise UsageError(
            f"{name}= takes True or False, got {value!r} "
            f"({type(value).__name__})",
            hint=hint or f"Pass {name}=True or {name}=False.",
        )


def refuse_unawaited_query(query: object, problem: str) -> QueryError:
    """Build the QueryError raised when an unawaited async query object is
    used as its result: `problem` says what was asked of it."""
    return QueryError(
        f"{type(query).__name__} is an unawaited query and {problem}",
        hint="Did you forget to await the query? Use `await ...` "
        "(or `async for` / `await ...to_list()` for multiple results).",
    )


ID_HINT = (
    "the id of a document is stored as '_id': write '_id' or the model "
    "field (for example Product.id)"
)


def refuse_id_name(
    name: str,
    stored_names: Collection[str],
    subject: str,
    example: str = "Model.id",
) -> None:
    """The text `id` (also as the start of a path, `id.x`) is not turned into
    `_id`, so it is refused unless a field is stored under the name `id`."""
    if name.split(".", 1)[0] == "id" and "id" not in stored_names:
        raise QueryError(
            f"{subject} {name!r} is refused: {ID_HINT}",
            hint=f"Use '_id' or the model field, for example {example}.",
        )


def refuse_id_in_filter(
    criteria: Mapping[Any, Any], stored_names: Collection[str]
) -> None:
    """`refuse_id_name` for the keys of a filter, also inside `$and`, `$or`
    and `$nor`."""
    for key, value in criteria.items():
        name = str(key)
        if name in ("$and", "$or", "$nor") and isinstance(value, list | tuple):
            for inner in value:
                if isinstance(inner, Mapping):
                    refuse_id_in_filter(inner, stored_names)
        else:
            refuse_id_name(name, stored_names, "the filter key")


def _update_targets(expressions: Sequence[object]) -> Iterator[str]:
    """The names of the fields that update expressions (operators, dicts and
    pipelines) write to."""
    for expr in expressions:
        if isinstance(expr, list):
            yield from _update_targets(expr)
        elif isinstance(expr, Mapping):
            for op, body in expr.items():
                if isinstance(body, Mapping):
                    for field_key, field_val in body.items():
                        yield str(field_key)
                        if op == "$rename":
                            yield str(field_val)
                elif op == "$unset":
                    targets = body if isinstance(body, list) else [body]
                    yield from map(str, targets)


def refuse_id_in_update(
    expressions: Sequence[object], stored_names: Collection[str]
) -> None:
    """`refuse_id_name` for the fields that an update writes to."""
    for name in _update_targets(expressions):
        refuse_id_name(name, stored_names, "the update field")


def refuse_id_mutation(expressions: Sequence[object]) -> None:
    """Refuse update expressions of a document that target `_id`."""
    for name in _update_targets(expressions):
        if name.split(".", 1)[0] == "_id":
            raise QueryError(
                f"cannot modify {name!r} in a document update: the document "
                "_id is immutable",
                hint="Remove '_id' from the update expression; to store a "
                "document under a new _id, insert a new document instead.",
            )


def check_count(method: str, n: object) -> None:
    """The argument of `limit()` or `skip()` is checked at the call, with
    `QueryError`: it must be a whole number, zero or more. `None` passes (it
    clears the value). A class gets a text and a hint that name the called
    method and the keyword that takes a projection model,
    `projection_model`."""
    if n is None:
        return
    if isinstance(n, type):
        raise QueryError(
            f"{method}() takes a whole number, got the class {n.__name__}. "
            f"A projection model is the keyword projection_model, not an "
            f"argument of {method}().",
            hint="Give a projection model as the keyword projection_model, "
            f"for example find_all(projection_model={n.__name__}), or call "
            f"project({n.__name__}); {method}() takes a number.",
        )
    if isinstance(n, bool) or not isinstance(n, int):
        raise QueryError(
            f"{method}() takes a whole number, got {n!r} "
            f"({type(n).__name__}). To leave it unset use {method}(None) "
            f"or {method}(0).",
            hint="Pass a whole number such as 10, or None to leave it unset.",
        )
    if n < 0:
        raise QueryError(
            f"{method}() takes zero or a positive number, got {n}. A "
            f"negative count has no meaning here: use {method}(0) or "
            f"{method}(None) to leave it unset, or sort the other way to "
            f"take rows from the end",
            hint="Pass 0 or a positive whole number; sort the other way to take rows from the end.",
        )


IGNORE_CACHE_WHY = "a write does not read the query cache"
IGNORE_CACHE_HINT = (
    "Leave ignore_cache out of the write call and out of find()."
)


def refuse_ignore_cache(
    pymongo_kwargs: Mapping[str, Any], action: str
) -> None:
    """Refuse `ignore_cache` passed to a write call with the same message,
    hint, and error code as `WRITE_REFUSALS`."""
    if "ignore_cache" in pymongo_kwargs:
        raise QueryError(
            f"{action}() does not take ignore_cache from the query: "
            f"{IGNORE_CACHE_WHY}.",
            hint=IGNORE_CACHE_HINT,
            code="query_option_refused",
        )


def refuse_bool_criterion(number: int, criterion: object) -> None:
    """Refuse a bare `bool` criterion with `QueryError` and a hint naming
    accepted criterion types."""
    if isinstance(criterion, bool):
        raise QueryError(
            f"criterion {number} got a bool, give a dict or a field "
            "expression",
            hint="Pass a dict such as {'name': 'a'} or a field "
            "expression such as Model.name == 'a'.",
        )


def refuse_on_conflict(pymongo_kwargs: Mapping[str, Any], where: str) -> None:
    """`on_conflict` is gone: the changes of an action are
    not merged into an update any more, so nothing can clash. It would go to
    the driver and fail there with a vague text, so it is refused here with
    the reason. `where` names the method that was called ("save()")."""
    if "on_conflict" in pymongo_kwargs:
        raise UsageError(
            f"on_conflict is not an option of {where} any more: what an "
            "Update action changes in the object is not written, only what "
            "you pass, so nothing can clash.",
            hint="Remove on_conflict from the call.",
        )


def check_pipeline(pipeline: object) -> None:
    """The pipeline of `aggregate()` is checked at the call, before any
    command is built: a list or a tuple (any sequence that is not a text)
    whose every stage is a dict. A generator or an iterator is refused
    because every await runs the pipeline again and it would be empty the
    second time; so are a single stage, a text, a number and `None`
    (Q-F27)."""
    hint = (
        "Pass a list of stages, each a dict, for example "
        "aggregate([{'$match': {'price': {'$gt': 3}}}])."
    )
    if isinstance(pipeline, Iterator):
        raise QueryError(
            f"aggregate() takes a list of stages, got "
            f"{type(pipeline).__name__}: the pipeline is run again by every "
            "await, and a generator is empty the second time",
            hint=hint,
        )
    if not isinstance(pipeline, Sequence) or isinstance(
        pipeline, str | bytes | bytearray
    ):
        raise QueryError(
            f"aggregate() takes a list of stages, got "
            f"{type(pipeline).__name__}",
            hint=hint,
        )
    for number, stage in enumerate(pipeline, 1):
        if not isinstance(stage, Mapping):
            raise QueryError(
                f"aggregate() takes a list of stages, and stage {number} is "
                f"a {type(stage).__name__}, not a dict",
                hint=hint,
            )


def refuse_number(method: str, field: object) -> None:
    """`sum`, `avg`, `max` and `min` take a field or an expression. A plain
    number is refused with a hint."""
    if isinstance(field, (int, float)):
        raise QueryError(
            f"{method}() takes a field or an expression, got the number "
            f"{field!r}. To count rows use count(); a constant goes "
            f"through the literal of the expression layer",
            hint="Pass a field or an expression, for example sum(Order.price); use count() to count rows.",
        )


def check_projection_model(where: str, projection_model: object) -> None:
    """The model of a projection is a pydantic model class, or None (none:
    the results are documents of the model). `project()` and the keyword
    `projection_model=` of `find()`, `find_one()`, `find_all()` and `get()`
    use this one check, so a wrong value (a number, a text, an instance, a
    class that is not a pydantic model) is a `QueryError` with a hint and not
    an `AttributeError` from inside the query."""
    if projection_model is None or (
        isinstance(projection_model, type)
        and issubclass(projection_model, BaseModel)
    ):
        return
    got = (
        f"the class {projection_model.__name__}, which is not a pydantic model"
        if isinstance(projection_model, type)
        else type(projection_model).__name__
    )
    raise QueryError(
        f"{where} takes a model class (a pydantic model such as "
        f"class Name(BaseModel)) or None, got {got}",
        hint="Pass the class itself, not a value or an instance; "
        "to select fields by name use a model with those fields.",
    )


def check_raw_projection(projection: object) -> None:
    """Validate the `projection` argument of `raw(projection=None)`.

    Accepts `None` (full stored document) or a `Mapping` with `str` keys.
    Refuses Pydantic model classes (pointing to `.project(...)`) and any other
    non-mapping type loudly with `QueryError` and a hint.
    """
    if projection is None:
        return
    if isinstance(projection, type) and issubclass(projection, BaseModel):
        raise QueryError(
            f"raw() takes a projection dict (such as {{'name': 1}}) or None, "
            f"got the model class {projection.__name__}",
            hint=f"Use .project({projection.__name__}) for a Pydantic "
            "projection model, or pass a dict such as {'name': 1} to .raw().",
        )
    if not isinstance(projection, Mapping):
        raise QueryError(
            f"raw() takes a projection mapping (such as {{'name': 1}}) or "
            f"None, got {type(projection).__name__}",
            hint="Pass a dict such as {'name': 1} or {'secret': 0}, or omit "
            "projection to read the full stored document.",
        )
    for key in projection:
        if not isinstance(key, str):
            raise QueryError(
                f"raw() projection keys must be str, got "
                f"{type(key).__name__} ({key!r})",
                hint="Pass a dict with str field names, such as {'name': 1}.",
            )


def check_on_error(value: object) -> None:
    """Validate `on_error=` strictly as an `OnError` enum member."""
    if not isinstance(value, OnError):
        raise QueryError(
            f"on_error= takes an OnError enum member (OnError.STRICT or "
            f"OnError.COLLECT), got {value!r} ({type(value).__name__})",
            hint="Pass OnError.STRICT or OnError.COLLECT from beanie.queries; "
            "raw strings are not accepted.",
        )


def check_raw_and_on_error(raw: bool, on_error: OnError) -> None:
    """Refuse combining `.raw()` with `on_error=OnError.COLLECT`."""
    if raw and on_error is OnError.COLLECT:
        raise QueryError(
            "raw() cannot be combined with on_error=OnError.COLLECT: raw() "
            "skips model validation, so there are no row validation errors "
            "to collect.",
            hint="Use either .raw() to read raw dicts or "
            "on_error=OnError.COLLECT without .raw() to collect model "
            "validation errors.",
        )


def check_session(session: object) -> None:
    """The session of a call is a client session or None, else `UsageError`
    at the call. The one check of `find()` and of every entry that keeps a
    session on a query (`_keep_session`)."""
    if session is not None and not isinstance(session, AsyncClientSession):
        raise UsageError(
            f"session= takes a client session or None, got "
            f"{type(session).__name__}",
            hint="Pass the session of `async with client.start_session()`.",
        )


def check_find_arguments(
    conditions: tuple[object, ...],
    *,
    session: object,
    ignore_cache: object,
    fetch_links: object,
    with_children: object,
    with_deleted: object,
    nesting_depth: object,
    nesting_depths_per_field: object,
) -> None:
    """The arguments of `find()`, `find_many()` and `find_one()` are checked
    at the call, before any request: a criterion is a dict, a mapping or a
    field expression; the flags are bool; the depth is a non-negative whole
    number; the depth per field is a mapping of such numbers; the session is a
    client session."""
    for number, criterion in enumerate(conditions, 1):
        refuse_bool_criterion(number, criterion)
        if isinstance(criterion, (int, float, str, bytes, list, tuple, set)):
            raise QueryError(
                f"criterion {number} is {type(criterion).__name__}, give a "
                f"dict or a field expression",
                hint="Pass a dict such as {'name': 'a'} or a field "
                "expression such as Model.name == 'a'.",
            )
    flags = {
        "ignore_cache": ignore_cache,
        "fetch_links": fetch_links,
        "with_children": with_children,
        "with_deleted": with_deleted,
    }
    for name, value in flags.items():
        require_bool(name, value)
    check_session(session)
    if nesting_depth is not None:
        _check_depth("nesting_depth=", nesting_depth)
    if nesting_depths_per_field is not None:
        if not isinstance(nesting_depths_per_field, Mapping):
            raise UsageError(
                f"nesting_depths_per_field= takes a mapping of field name "
                f"to depth, got {type(nesting_depths_per_field).__name__}",
                hint="Pass {'field': 1} or None.",
            )
        for field, depth in nesting_depths_per_field.items():
            _check_depth(f"nesting_depths_per_field[{field!r}]", depth)


def _check_depth(where: str, depth: object) -> None:
    # a whole number is anything with `__index__` (an int, a numpy integer),
    # except bool; no `except` is needed to ask
    if (
        isinstance(depth, bool)
        or not isinstance(depth, SupportsIndex)
        or operator.index(depth) < 0
    ):
        raise UsageError(
            f"{where} takes a whole number, zero or more, got {depth!r}",
            hint="Pass 0 or a positive whole number.",
        )
