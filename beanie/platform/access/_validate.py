"""
The gate in front of the database for filters and aggregation pipelines.

Whatever builds a query ends up as a filter or a pipeline, and this module
decides whether it may run. It refuses, in every mode:

- server-side JavaScript (`$where`, `$function`, `$accumulator`) at any depth,
- administrative and long-lived stages,
- stages it does not know (new server stages are opt-in, never silently
  allowed).

`$out` and `$merge`: a read never writes.
Joins (`$lookup`, `$unionWith`, `$graphLookup`) cannot reach denied
collections, and size, depth and stage-count limits hold throughout, sub
pipelines included.

Validation returns warnings (never errors) for fields that are not in the
known schema, with a close match when there is one; inferred schemas can
miss rare fields, so an unknown field is not a reason to refuse.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Mapping, Sequence
from typing import Any

from bson import Code, Regex

from beanie._odm.utils.close_match import close_match, close_text
from beanie._pipeline import (
    WRITE_STAGES as _WRITE_STAGES,
)
from beanie._pipeline import (
    is_forbidden_javascript_or_internal_operator,
    is_internal_operator,
    name_of,
)
from beanie.exceptions import PolicyError, StateError
from beanie.platform.access._policy import Policy

_REGEX = frozenset({"$regex", "$regexMatch", "$regexFind", "$regexFindAll"})
_JSON_SCHEMA_REGEX = frozenset({"pattern", "patternProperties"})
_LOGICAL = frozenset({"$and", "$or", "$nor"})

_FORBIDDEN_STAGES = frozenset(
    {
        "$currentOp",
        "$listSessions",
        "$listLocalSessions",
        "$planCacheStats",
        "$shardedDataDistribution",
        "$changeStream",
        "$changeStreamSplitLargeEvent",
        "$listSearchIndexes",
        "$listSampledQueries",
        "$queryStats",
        # the host name and the counters of a whole collection
        "$collStats",
        "$indexStats",
    }
)
_READ_STAGES = frozenset(
    {
        "$addFields",
        "$bucket",
        "$bucketAuto",
        "$count",
        "$densify",
        "$documents",
        "$facet",
        "$fill",
        "$geoNear",
        "$graphLookup",
        "$group",
        "$limit",
        "$lookup",
        "$match",
        "$project",
        "$redact",
        "$replaceRoot",
        "$replaceWith",
        "$sample",
        "$search",
        "$searchMeta",
        "$set",
        "$setWindowFields",
        "$skip",
        "$sort",
        "$sortByCount",
        "$unionWith",
        "$unset",
        "$unwind",
        "$vectorSearch",
    }
)


_RESHAPE_STAGES = frozenset(
    {
        "$bucket",
        "$bucketAuto",
        "$count",
        "$group",
        "$project",
        "$replaceRoot",
        "$replaceWith",
        "$sortByCount",
    }
)


class _Check:
    """State shared while walking one filter or pipeline."""

    def __init__(
        self,
        policy: Policy,
        known: Collection[str] | None,
        database: str | None = None,
        *,
        known_for: Callable[[str], Collection[str] | None] | None = None,
    ) -> None:
        self.policy = policy
        self.database = database
        self.known = None if known is None else set(known) | {"_id"}
        self.known_for = known_for
        # a hint is looked for only in the first `MAX_HINTS` unknown names
        # (each look is a scan of all the known ones)
        self.reported: set[str] = set()
        self.stages = 0
        self.warnings: list[str] = []
        # the unknown names past `MAX_WARNINGS`, counted and not listed
        self.unlisted = 0

    # ---------------------------------------------------------- scanning

    def scan(
        self,
        value: Any,
        path: str,
        depth: int,
        *,
        in_json_schema: bool = False,
    ) -> None:
        """Walk any nested value looking for forbidden operators."""
        if depth > self.policy.max_filter_depth:
            raise PolicyError(
                f"the query is nested too deep at {path or 'the top'} "
                f"(limit {self.policy.max_filter_depth})",
                hint="Simplify it, or split it into several queries.",
            )
        if isinstance(value, Code):
            raise PolicyError(
                f"a JavaScript value is never allowed (found at "
                f"{path or 'the top'})",
                hint="Use query operators or $expr instead.",
            )
        if isinstance(value, Regex | re.Pattern):
            # Extended JSON turns {"$regex": ...} into a Regex value before
            # the query reaches this gate, so the value counts as well as
            # the operator name.
            if not self.policy.allow_regex:
                raise PolicyError(
                    f"regex matching is switched off by the policy (found "
                    f"at {path or 'the top'})",
                    hint="Filter with equality or range operators.",
                )
            return
        if isinstance(value, Mapping):
            for key, inner in value.items():
                where = f"{path}.{key}" if path else str(key)
                if is_forbidden_javascript_or_internal_operator(key):
                    if is_internal_operator(key):
                        raise PolicyError(
                            f"'{key}' is an internal server operator and is "
                            f"never allowed (found at {where})",
                            hint="Use documented query or aggregation "
                            "operators instead.",
                        )
                    raise PolicyError(
                        f"'{key}' runs server-side JavaScript and is never "
                        f"allowed (found at {where})",
                        hint="Use query operators or $expr with $gt, $and, "
                        "$regexMatch and similar instead.",
                    )
                if (
                    key in _REGEX
                    or (in_json_schema and key in _JSON_SCHEMA_REGEX)
                ) and not self.policy.allow_regex:
                    raise PolicyError(
                        f"regex matching ('{key}') is switched off by the "
                        f"policy (found at {where})",
                        hint="Filter with equality or range operators.",
                    )
                self.scan(
                    inner,
                    where,
                    depth + 1,
                    in_json_schema=in_json_schema or key == "$jsonSchema",
                )
        elif isinstance(value, list | tuple):
            for index, inner in enumerate(value):
                self.scan(
                    inner,
                    f"{path}[{index}]",
                    depth + 1,
                    in_json_schema=in_json_schema,
                )

    # --------------------------------------------------------- unknown fields

    def check_fields(self, filter: Mapping[str, Any]) -> None:
        if self.known is None:
            return
        for key, value in filter.items():
            if key in _LOGICAL and isinstance(value, list | tuple):
                for clause in value:
                    if isinstance(clause, Mapping):
                        self.check_fields(clause)
            elif not key.startswith("$"):
                self.check_field(key)

    def check_field_refs(self, value: Any) -> None:
        """Check every `$field` reference inside an aggregation expression."""
        if self.known is None:
            return
        if isinstance(value, str):
            if len(value) > 1 and value[0] == "$" and value[1] != "$":
                self.check_field(value[1:])
        elif isinstance(value, Mapping):
            for key, inner in value.items():
                if key == "$literal":
                    continue
                self.check_field_refs(inner)
        elif isinstance(value, list | tuple):
            for inner in value:
                self.check_field_refs(inner)

    def check_field(self, key: str) -> None:
        known = self.known
        if known is None:
            raise StateError(
                "a field was checked without a known schema",
                hint="This is a bug in Beanie: report it.",
            )
        first = key.split(".", 1)[0]
        if first in known:
            return
        if key in self.reported:
            return
        message = (
            f"field '{key}' is not in the known schema of this collection"
        )
        if len(self.reported) < MAX_HINTS:
            message += close_text(close_match(first, known))
        self.reported.add(key)
        if len(self.warnings) < MAX_WARNINGS:
            self.warnings.append(message)
        else:
            self.unlisted += 1

    def result(self) -> tuple[str, ...]:
        """The warnings; the names past the limit are one closing line."""
        if not self.unlisted:
            return tuple(self.warnings)
        return (
            *self.warnings,
            f"... and {self.unlisted} more unknown fields",
        )

    # ------------------------------------------------------------ collections

    def check_collection(self, stage: str, target: Any) -> None:
        name = name_of(target)
        if name is not None and not self.policy.collection_allowed(name):
            raise PolicyError(
                f"{stage} cannot use the collection '{name}': it is not "
                "available under this policy",
                hint="List the collections to see which ones can be used.",
            )
        if isinstance(target, Mapping):
            self.check_database(stage, target.get("db"))

    def check_database(self, stage: str, database: Any) -> None:
        """Nothing may reach into a database other than the one in use."""
        if database is None or database == self.database:
            return
        raise PolicyError(
            f"{stage} cannot use another database ('{database}'): only "
            "the current database is available",
            hint="Name just the collection, without a database.",
        )

    # -------------------------------------------------------------- pipelines

    def _known_for_collection(self, target: str | None) -> set[str] | None:
        if target is None or self.known_for is None:
            return None
        fields = self.known_for(target)
        return None if fields is None else set(fields) | {"_id"}

    def pipeline(self, pipeline: Any, path: str, depth: int) -> None:
        if not isinstance(pipeline, list | tuple):
            raise PolicyError(
                f"a pipeline must be a list of stages, got "
                f"{type(pipeline).__name__}",
                hint="Write the pipeline as a list of stage objects.",
            )
        previous = self.known
        try:
            for index, stage in enumerate(pipeline):
                self.stage(stage, f"{path}[{index}]", depth)
        finally:
            self.known = previous

    def stage(self, stage: Any, path: str, depth: int) -> None:
        if not isinstance(stage, Mapping) or len(stage) != 1:
            raise PolicyError(
                f"stage {path} must be an object with exactly one key "
                "(the stage name)",
                hint='For example {"$match": {...}}.',
            )
        ((name, spec),) = stage.items()
        self.stages += 1
        if self.stages > self.policy.max_pipeline_stages:
            raise PolicyError(
                f"the pipeline has too many stages (limit "
                f"{self.policy.max_pipeline_stages}, sub-pipelines included)",
                hint="Combine steps or split the work into several queries.",
            )
        if is_internal_operator(name):
            raise PolicyError(
                f"'{name}' is an internal server operator and is never "
                f"allowed (found at {path})",
                hint="Use documented query or aggregation operators instead.",
            )
        if name in _FORBIDDEN_STAGES:
            raise PolicyError(
                f"the stage '{name}' is administrative and never allowed",
                hint="Use the other stages of the pipeline.",
            )
        if name in _WRITE_STAGES:
            raise PolicyError(
                "$out and $merge write to the database, so they are not "
                "allowed in a read",
                hint="Store a result with your application code; the "
                "change tool does not write the result of a pipeline.",
            )
        if name not in _READ_STAGES:
            raise PolicyError(
                f"the stage '{name}' is unknown or not allowed",
                hint="Use one of the documented aggregation stages.",
            )
        self.scan(spec, f"{path}.{name}", depth + 1)
        self.stage_details(name, spec, path, depth)

    def stage_details(
        self, name: str, spec: Any, path: str, depth: int
    ) -> None:
        if name == "$match" and isinstance(spec, Mapping):
            self.check_fields(spec)
        elif name == "$lookup" and isinstance(spec, Mapping):
            self.check_collection(name, spec.get("from"))
            if "pipeline" in spec:
                previous = self.known
                self.known = self._known_for_collection(
                    name_of(spec.get("from"))
                )
                try:
                    self.pipeline(
                        spec["pipeline"], f"{path}.pipeline", depth + 1
                    )
                finally:
                    self.known = previous
            if isinstance(spec.get("as"), str) and self.known is not None:
                self.known = set(self.known) | {spec["as"]}
        elif name == "$unionWith":
            self.check_collection(name, spec)
            target = name_of(spec)
            if isinstance(spec, Mapping) and "pipeline" in spec:
                previous = self.known
                self.known = self._known_for_collection(target)
                try:
                    self.pipeline(
                        spec["pipeline"], f"{path}.pipeline", depth + 1
                    )
                finally:
                    self.known = previous
            other = self._known_for_collection(target)
            self.known = (
                None
                if self.known is None or other is None
                else set(self.known) | other
            )
        elif name == "$graphLookup" and isinstance(spec, Mapping):
            self.check_collection(name, spec.get("from"))
            if isinstance(spec.get("as"), str) and self.known is not None:
                self.known = set(self.known) | {spec["as"]}
        elif name == "$facet" and isinstance(spec, Mapping):
            for facet, sub in spec.items():
                self.pipeline(sub, f"{path}.{facet}", depth + 1)
            self.known = {str(key) for key in spec} | {"_id"}
        elif name in ("$addFields", "$set") and isinstance(spec, Mapping):
            if self.known is not None:
                self.known = set(self.known) | {
                    str(key).split(".", 1)[0] for key in spec
                }
        elif name == "$sort" and isinstance(spec, Mapping):
            if self.known is not None:
                for key in spec:
                    if isinstance(key, str) and not key.startswith("$"):
                        self.check_field(key)
        elif name == "$group" and isinstance(spec, Mapping):
            if self.known is not None:
                for value in spec.values():
                    self.check_field_refs(value)
                self.known = {str(key) for key in spec} | {"_id"}
        elif name in _RESHAPE_STAGES:
            self.known = None


MAX_QUERY_NODES = 20_000
MAX_HINTS = 20  # unknown names that get a "did you mean" look
MAX_WARNINGS = 100  # unknown names that are listed, one warning each


def _check_size(value: Any) -> None:
    """
    Refuse a query with an absurd number of parts before anything walks it:
    the checks below visit nested parts again at every level.
    """
    pending = [value]
    seen = 0
    while pending:
        item = pending.pop()
        seen += 1
        if seen > MAX_QUERY_NODES:
            raise PolicyError(
                f"the query is too large (more than {MAX_QUERY_NODES} parts)",
                hint="Split it into several smaller queries.",
            )
        if isinstance(item, Mapping):
            pending.extend(item.keys())
            pending.extend(item.values())
        elif isinstance(item, list | tuple):
            pending.extend(item)


def validate_filter(
    filter: Mapping[str, Any],
    policy: Policy,
    *,
    known_fields: Collection[str] | None = None,
    database: str | None = None,
) -> tuple[str, ...]:
    """
    Check a find filter. Returns warnings; raises `PolicyError` to refuse.
    """
    _check_size(filter)
    check = _Check(policy, known_fields, database)
    check.scan(filter, "", 1)
    check.check_fields(filter)
    return check.result()


def validate_pipeline(
    pipeline: Sequence[Mapping[str, Any]],
    policy: Policy,
    *,
    known_fields: Collection[str] | None = None,
    known_for: Callable[[str], Collection[str] | None] | None = None,
    database: str | None = None,
) -> tuple[str, ...]:
    """
    Check an aggregation pipeline. Returns warnings; raises `PolicyError`.

    `database` is the database in use. A stage that names another database
    is refused, and so is one that names any database when this is not given.
    """
    _check_size(pipeline)
    check = _Check(policy, known_fields, database, known_for=known_for)
    check.pipeline(pipeline, "", 1)
    return check.result()


# -------------------------------------------- projections and updates

# What a projection may hold as a value of a field: a flag, or one of these
# operators, or an expression of the aggregation language (a string path or
# an object of `$` operators).
_PROJECTION_OPERATORS = frozenset({"$slice", "$elemMatch", "$meta"})

# The operators of an update document. An update with a pipeline (a list) is
# not offered here.
_UPDATE_OPERATORS = frozenset(
    {
        "$set",
        "$unset",
        "$inc",
        "$mul",
        "$min",
        "$max",
        "$rename",
        "$currentDate",
        "$setOnInsert",
        "$push",
        "$pull",
        "$pullAll",
        "$addToSet",
        "$pop",
        "$bit",
    }
)


def _is_flag(value: Any) -> bool:
    return isinstance(value, bool) or (
        isinstance(value, int | float) and value in (0, 1)
    )


def validate_projection(
    projection: Mapping[str, Any],
    policy: Policy,
    *,
    known_fields: Collection[str] | None = None,
) -> tuple[str, ...]:
    """
    Check the projection of a find. Returns warnings; raises `PolicyError`.

    It must be an object. A field is included (1, true) or excluded (0,
    false), and the two cannot be mixed except for `_id`. A value may also be
    `$slice`, `$elemMatch` or `$meta`, or an expression. JavaScript is never
    allowed. A field the schema does not know is a warning.
    """
    if not isinstance(projection, Mapping):
        raise PolicyError(
            f"a projection must be an object, got {type(projection).__name__}",
            hint='For example {"name": 1, "price": 1}.',
        )
    _check_size(projection)
    check = _Check(policy, known_fields)
    check.scan(projection, "", 1)
    include: list[str] = []
    exclude: list[str] = []
    for key, value in projection.items():
        if _is_flag(value):
            if value and key != "_id":
                include.append(key)
            elif not value:
                exclude.append(key)
        elif (
            isinstance(value, Mapping) and set(value) <= _PROJECTION_OPERATORS
        ):
            include.append(key)
        else:
            include.append(key)  # an expression computes a field
    if include and [k for k in exclude if k != "_id"]:
        raise PolicyError(
            "a projection cannot include some fields and exclude others "
            f"(include: {', '.join(include)}; exclude: "
            f"{', '.join(k for k in exclude if k != '_id')})",
            hint="Name the fields to keep, or the fields to leave out, not "
            "both (only _id may be turned off next to included fields).",
        )
    for key in projection:
        if not key.startswith("$") and check.known is not None:
            check.check_field(key)
    return check.result()


def validate_update(
    changes: Mapping[str, Any],
    policy: Policy,
    *,
    known_fields: Collection[str] | None = None,
) -> tuple[str, ...]:
    """
    Check an update document. Returns warnings; raises `PolicyError`.

    It must be a non-empty object of update operators (`$set`, `$inc`, ...),
    each with an object as its body. JavaScript is never allowed. A field the
    schema does not know is a warning.
    """
    if not isinstance(changes, Mapping):
        raise PolicyError(
            f"an update must be an object of operators, got "
            f"{type(changes).__name__}",
            hint='For example {"$set": {"status": "done"}}.',
        )
    _check_size(changes)
    if not changes or not all(str(key).startswith("$") for key in changes):
        raise PolicyError(
            "an update must use operators such as $set or $inc, "
            "not a replacement document",
            hint='For example {"$set": {"status": "done"}}.',
        )
    check = _Check(policy, known_fields)
    check.scan(changes, "", 1)
    for operator, body in changes.items():
        if operator not in _UPDATE_OPERATORS:
            raise PolicyError(
                f"'{operator}' is not an update operator that is available",
                hint="Use one of: "
                + ", ".join(sorted(_UPDATE_OPERATORS))
                + ".",
            )
        if not isinstance(body, Mapping) or not body:
            raise PolicyError(
                f"the body of {operator} must be an object of fields",
                hint=f'For example {{"{operator}": {{"field": value}}}}.',
            )
        if check.known is not None:
            for field_name in body:
                check.check_field(str(field_name))
    return check.result()
