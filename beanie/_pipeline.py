"""Which collections a pipeline reads.

One rule for every reader: the query spec (the tool and the admin page check
rights on its `reads`), the access layer (rights, ids) and the
dependencies of a view. A stage that joins another collection names it in
`from` (`$lookup`, `$graphLookup`) or in `coll` (`$unionWith`); the name is
text, or an object with `coll` and `db`. A stage may carry a sub-pipeline, and
`$facet` carries several, at any depth.

A form that is not one of these is refused, not skipped: a skipped join is a
collection nobody checked.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from beanie.exceptions import QueryError

JAVASCRIPT_OPERATORS: frozenset[str] = frozenset(
    {"$function", "$accumulator", "$where"}
)
INTERNAL_OPERATOR_PREFIX: str = "$_internal"
WRITE_STAGES: frozenset[str] = frozenset({"$out", "$merge"})


def is_internal_operator(key: Any) -> bool:
    """Whether `key` uses MongoDB's server-reserved `$_internal*` prefix."""
    return isinstance(key, str) and key.lower().startswith(
        INTERNAL_OPERATOR_PREFIX
    )


def is_forbidden_javascript_or_internal_operator(key: Any) -> bool:
    """Whether `key` is a JavaScript operator or a server-internal
    `$_internal*` operator."""
    return is_internal_operator(key) or (
        isinstance(key, str) and key.lower() in JAVASCRIPT_OPERATORS
    )


# Stages that MongoDB requires as the first stage of a pipeline and that
# produce collection documents (scope `$match` goes immediately after them).
DOCUMENT_SOURCE_STAGES: frozenset[str] = frozenset(
    {
        "$geoNear",
        "$search",
        "$vectorSearch",
    }
)

# Stages that MongoDB requires as the first stage of a pipeline and that
# produce metadata or literal documents rather than collection rows (model
# scope `$match` must not be prepended or appended).
METADATA_SOURCE_STAGES: frozenset[str] = frozenset(
    {
        "$collStats",
        "$indexStats",
        "$listSearchIndexes",
        "$searchMeta",
        "$planCacheStats",
        "$listLocalSessions",
        "$listSampledQueries",
        "$documents",
    }
)


def leading_stage_name(stages: Sequence[Mapping[str, Any]]) -> str | None:
    """The operator name of the first stage in `stages`, or None when empty."""
    if not stages or not stages[0]:
        return None
    return next(iter(stages[0]))


_JOINS = ("$lookup", "$graphLookup", "$unionWith")


def _refuse(stage: str, what: str) -> QueryError:
    return QueryError(
        f"{stage}: {what}",
        hint="Name the collection as text ('from': 'orders') or as an "
        "object ('from': {'db': 'shop', 'coll': 'orders'}); "
        "$unionWith takes the name or {'coll': 'orders', 'pipeline': [...]}.",
    )


def name_of(target: Any) -> str | None:
    """The collection a `from` or a `$unionWith` target names: the text, or
    the `coll` of an object; None when it is neither."""
    if isinstance(target, Mapping):
        target = target.get("coll")
    return target if isinstance(target, str) and target else None


def _is_documents_pipeline(pipeline: Any) -> bool:
    """Whether `pipeline` is a non-empty sub-pipeline starting with `$documents`."""
    if not isinstance(pipeline, list | tuple) or not pipeline:
        return False
    first = pipeline[0]
    return (
        isinstance(first, Mapping)
        and leading_stage_name([first]) == "$documents"
    )


def source_of(stage: str, body: Any) -> str | None:
    """The collection the stage `stage` (with the body `body`) reads, or None
    when it is not a join or names none (a join that starts from `$documents`).

    :raises QueryError: the join names its collection in a form that is not
        known
    """
    if stage not in _JOINS:
        return None
    if stage == "$unionWith" and isinstance(body, str):
        target: Any = body
    elif isinstance(body, Mapping):
        key = "coll" if stage == "$unionWith" else "from"
        if key not in body:
            if (
                stage != "$graphLookup"
                and _is_documents_pipeline(body.get("pipeline"))
                and (stage != "$unionWith" or set(body) == {"pipeline"})
            ):
                return None
            raise _refuse(
                stage,
                "the collection is missing (give a collection name or a "
                "'$documents' pipeline)",
            )
        target = body[key]
    else:
        raise _refuse(stage, f"its body is a {type(body).__name__}")
    name = name_of(target)
    if name is None:
        raise _refuse(stage, "the collection is not a name")
    return name


def target_of(stage: str, body: Any) -> str | None:
    """The collection the stage `stage` (`$out` or `$merge`) writes, or None
    when it is not a write stage.

    :raises QueryError: the stage names its collection in a form that is not
        known
    """
    if stage not in WRITE_STAGES:
        return None
    target: Any = body
    if stage == "$merge" and isinstance(body, Mapping):
        target = body.get("into")
    name = name_of(target)
    if name is None:
        raise QueryError(
            f"{stage}: the collection is not a name",
            hint="Name the collection as text ('$out': 'copy') or as an "
            "object ('$out': {'db': 'shop', 'coll': 'copy'}); $merge takes "
            "the same in `into`.",
        )
    return name


@dataclass(frozen=True, slots=True)
class Reads:
    """What a pipeline touches: the collections it reads (joins) and the ones
    it writes (`$out`, `$merge`), each once, in the order they are met."""

    reads: tuple[str, ...]
    writes: tuple[str, ...]


def _walk(pipeline: Any, *, writes: bool) -> Reads:
    """The walk of `reads_of`; the write stages are read only when `writes`."""
    reads: list[str] = []
    written: list[str] = []
    stack: list[Any] = [pipeline]
    while stack:
        node = stack.pop()
        if isinstance(node, Mapping):
            for key, body in node.items():
                if not isinstance(key, str):
                    continue
                name = source_of(key, body)
                if name is not None and name not in reads:
                    reads.append(name)
                if not writes:
                    continue
                target = target_of(key, body)
                if target is not None and target not in written:
                    written.append(target)
            stack.extend(reversed(list(node.values())))
        elif isinstance(node, list | tuple):
            stack.extend(reversed(node))
    return Reads(tuple(reads), tuple(written))


def reads_of(pipeline: Any) -> Reads:
    """The collections a pipeline reads and writes: the one walker. A join or
    a write stage in a sub-pipeline or in `$facet` counts at any depth.
    Anything that is not a list or an object has none. Every key of every
    object is read, so a data object that has a key called `$out` or `$merge`
    is read as that stage: a form that is not a name is refused loudly, never
    skipped.

    :raises QueryError: a stage names its collection in a form that is not
        known
    """
    return _walk(pipeline, writes=True)


def pipeline_sources(pipeline: Any) -> list[str]:
    """The collections a pipeline reads, in the order they are met, each once
    (the `reads` of `reads_of`). A write stage is not looked at: its
    collection is not read, and a malformed one is refused where the stages
    are checked."""
    return list(_walk(pipeline, writes=False).reads)
